"""Keep an OpenCode stdio connection across a Nexus MCP session loss.

The transport factory always uses the same client, origin, TLS settings and caller.
Only a single outstanding, side-effect-free discovery request can be repeated.
"""

from __future__ import annotations

import anyio
from mcp_types import (
    INVALID_REQUEST,
    JSONRPCError,
    JSONRPCNotification,
    JSONRPCRequest,
    JSONRPCResponse,
)

_DISCOVERY = frozenset(
    {
        "access_status",
        "get_tool",
        "list_available_tools",
        "list_tool_namespaces",
        "search_tools",
    }
)


def _safe_metadata(request):
    if request.method in ("tools/list", "ping"):
        return True
    name = (request.params or {}).get("name")
    return (
        request.method == "tools/call" and isinstance(name, str) and name in _DISCOVERY
    )


def _expired(reply):
    # The pinned MCP server sends -32600 for a missing session. The client
    # translates a bodyless 404 on an established session to "Session terminated".
    return (
        isinstance(reply, JSONRPCError)
        and reply.error.code == INVALID_REQUEST
        and reply.error.message in ("Session not found", "Session terminated")
    )


def _negotiation(reply):
    if isinstance(reply, JSONRPCResponse) and isinstance(reply.result, dict):
        version = reply.result.get("protocolVersion")
        caps = reply.result.get("capabilities")
        if isinstance(version, str) and isinstance(caps, dict):
            return version, caps
    return None


async def _renew(streams, hello, ready, negotiated):
    incoming, outgoing = streams
    with anyio.fail_after(15):
        await outgoing.send(hello)
        answer = await incoming.receive()
        if (
            isinstance(answer, Exception)
            or _negotiation(answer.message) != negotiated
            or answer.message.id != hello.message.id
        ):
            raise RuntimeError(
                "Nexus did not confirm the previous protocol and capabilities"
            )
        await outgoing.send(ready)


async def forward_sessions(from_client, to_client, connect):
    """Preserve concurrent traffic and never resubmit an execution request."""
    publish, receive = anyio.create_memory_object_stream(4)
    local = object()

    async def pump(source, tag):
        async for event in source:
            if isinstance(event, Exception):
                raise event
            await publish.send((tag, event))
        await publish.send((tag, None))

    hello = ready = negotiated = repeat = None
    pending = {}
    server_requests = set()
    retried = object()
    renew = False
    # Closing the stdio writer on input EOF lets the SDK drain and exit.
    async with (
        from_client,
        to_client,
        publish,
        receive,
        anyio.create_task_group() as downstream,
    ):
        downstream.start_soon(pump, from_client, local)
        try:
            while True:
                generation = object()
                async with connect() as streams, anyio.create_task_group() as upstream:
                    incoming, outgoing = streams
                    if renew:
                        await _renew(streams, hello, ready, negotiated)
                        renew = False
                        if repeat is not None:
                            # This id remains tracked but can never be repeated twice.
                            retried = repeat.message.id
                            pending[retried] = None
                            await outgoing.send(repeat)
                            repeat = None
                    upstream.start_soon(pump, incoming, generation)
                    while True:
                        tag, event = await receive.receive()
                        if tag is not local and tag is not generation:
                            continue
                        if event is None:
                            upstream.cancel_scope.cancel()
                            return
                        msg = event.message
                        if tag is local:
                            if isinstance(msg, JSONRPCRequest):
                                if msg.id in pending:
                                    raise RuntimeError("Duplicate active request id")
                                if msg.method == "initialize":
                                    hello, ready, negotiated = event, None, None
                                if msg.id == retried:
                                    retried = object()
                                pending[msg.id] = event if _safe_metadata(msg) else None
                            elif isinstance(msg, JSONRPCNotification):
                                if msg.method == "notifications/initialized":
                                    ready = event
                                elif msg.method == "notifications/cancelled":
                                    pending.pop(
                                        (msg.params or {}).get("requestId"), None
                                    )
                            elif isinstance(msg, (JSONRPCResponse, JSONRPCError)):
                                server_requests.discard(msg.id)
                            await outgoing.send(event)
                            continue

                        if isinstance(msg, JSONRPCRequest):
                            server_requests.add(msg.id)
                        elif (
                            isinstance(msg, (JSONRPCResponse, JSONRPCError))
                            and msg.id in pending
                        ):
                            saved = pending.pop(msg.id)
                            if hello and msg.id == hello.message.id and ready is None:
                                negotiated = _negotiation(msg)
                            if (
                                _expired(msg)
                                and msg.id != retried
                                and not pending
                                and not server_requests
                                and hello
                                and ready
                                and negotiated
                            ):
                                if saved is None:
                                    # Report the original failure first, including for
                                    # reads, batch, Python, scoped calls and writes.
                                    await to_client.send(event)
                                repeat = saved
                                renew = True
                                upstream.cancel_scope.cancel()
                                break
                        await to_client.send(event)
        finally:
            downstream.cancel_scope.cancel()
