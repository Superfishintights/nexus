"""Exercise the real MCP transport against an in-memory HTTP endpoint."""

import json
import unittest
from collections import Counter
from contextlib import asynccontextmanager

import anyio
import httpx2
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.message import SessionMessage
from mcp_types import JSONRPCError, JSONRPCNotification, JSONRPCRequest, JSONRPCResponse

from session_relay import forward_sessions


def request(i, name):
    if name == "tools/list":
        return SessionMessage(
            JSONRPCRequest(jsonrpc="2.0", id=i, method=name, params={})
        )
    return SessionMessage(
        JSONRPCRequest(
            jsonrpc="2.0",
            id=i,
            method="tools/call",
            params={"name": name, "arguments": {}},
        )
    )


HELLO = SessionMessage(
    JSONRPCRequest(
        jsonrpc="2.0",
        method="initialize",
        id=0,
        params={
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "offline", "version": "1"},
        },
    )
)
START = SessionMessage(
    JSONRPCNotification(jsonrpc="2.0", method="notifications/initialized")
)


class Endpoint:
    def __init__(self):
        self.counts = Counter()
        self.generation = 0
        self.fail = None
        self.queue = []
        self.hold = None
        self.entered = None
        self.protocol_change = False

    async def __call__(self, req):
        assert req.url.host == "fixture.invalid" and req.headers["x-profile"] == "one"
        if req.method == "GET":
            return httpx2.Response(405)
        if req.method == "DELETE":
            return httpx2.Response(200)
        assert req.method == "POST"
        data = json.loads(req.content)
        method = data["method"]
        name = data.get("params", {}).get("name", method)
        self.counts[name] += 1
        self.queue.append(name)
        if method == "initialize":
            self.generation += 1
            assert "mcp-session-id" not in req.headers
            result = {
                "protocolVersion": "2025-06-18",
                "capabilities": {}
                if self.protocol_change and self.generation > 1
                else {"tools": {}},
                "serverInfo": {"name": "synthetic", "version": "1"},
            }
            return httpx2.Response(
                200,
                headers={"mcp-session-id": f"session-{self.generation}"},
                json={"jsonrpc": "2.0", "id": data["id"], "result": result},
            )
        if "id" not in data:
            return httpx2.Response(202)
        if name == "slow" and self.hold:
            self.entered.set()
            await self.hold.wait()
        mode = self.fail
        if mode not in ("always",):
            self.fail = None
        if mode in ("lost", "always"):
            return httpx2.Response(
                404,
                json={
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32600, "message": "Session not found"},
                },
            )
        if mode == "empty":
            return httpx2.Response(404)
        if mode == "missing":
            return httpx2.Response(
                404,
                json={
                    "jsonrpc": "2.0",
                    "id": data["id"],
                    "error": {"code": -32601, "message": "Method not found"},
                },
            )
        if mode in ("denied", "auth", "bad", "busy"):
            return httpx2.Response(
                {"auth": 401, "denied": 403, "bad": 400, "busy": 503}[mode]
            )
        if mode == "provider":
            return httpx2.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": data["id"],
                    "result": {
                        "isError": True,
                        "content": [{"type": "text", "text": "Session not found"}],
                    },
                },
            )
        return httpx2.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": data["id"],
                "result": {"name": name, "session": req.headers["mcp-session-id"]},
            },
        )


@asynccontextmanager
async def channel(endpoint, relay=forward_sessions):
    sends, from_client = anyio.create_memory_object_stream(8)
    to_client, receives = anyio.create_memory_object_stream(8)
    async with (
        sends,
        from_client,
        to_client,
        receives,
        httpx2.AsyncClient(
            transport=httpx2.MockTransport(endpoint), headers={"x-profile": "one"}
        ) as client,
    ):

        def connect():
            return streamable_http_client(
                "https://fixture.invalid/mcp", http_client=client
            )

        with anyio.fail_after(5):
            async with anyio.create_task_group() as tasks:
                tasks.start_soon(relay, from_client, to_client, connect)
                await sends.send(HELLO)
                reply = await receives.receive()
                assert isinstance(reply.message, JSONRPCResponse)
                await sends.send(START)
                try:
                    yield sends, receives
                finally:
                    await sends.aclose()


class Tests(unittest.TestCase):
    def test_discovery(self):
        async def run():
            for name in (
                "access_status",
                "get_tool",
                "search_tools",
                "list_tool_namespaces",
                "list_available_tools",
                "tools/list",
            ):
                for mode in ("lost", "empty"):
                    api = Endpoint()
                    async with channel(api) as (send, recv):
                        api.fail = mode
                        await send.send(request(1, name))
                        r = (await recv.receive()).message
                        self.assertEqual(r.id, 1)
                        self.assertEqual(r.result["session"], "session-2")
                        await send.send(request(2, "invoke_tool"))
                        self.assertEqual(
                            (await recv.receive()).message.result["session"],
                            "session-2",
                        )
                    self.assertEqual(api.counts["initialize"], 2)
                    self.assertEqual(api.counts[name], 2)
                    self.assertEqual(api.counts["invoke_tool"], 1)

        anyio.run(run)

    def test_never_replay_an_execution(self):
        async def run():
            for name in (
                "invoke_tool",
                "run_code",
                "run_scoped",
                "batch_read",
                "write",
                "get_tool_extra",
            ):
                api = Endpoint()
                async with channel(api) as (send, recv):
                    api.fail = "lost"
                    await send.send(request(1, name))
                    failure = (await recv.receive()).message
                    self.assertIsInstance(failure, JSONRPCError)
                    self.assertEqual(failure.id, 1)
                    await send.send(request(2, "access_status"))
                    self.assertEqual(
                        (await recv.receive()).message.result["session"], "session-2"
                    )
                self.assertEqual(api.counts[name], 1)

        anyio.run(run)

    def test_no_recovery_for_denial_provider_error_or_wrong_method(self):
        async def run():
            for mode in ("denied", "auth", "bad", "busy", "missing", "provider"):
                api = Endpoint()
                async with channel(api) as (send, recv):
                    api.fail = mode
                    await send.send(request(1, "access_status"))
                    r = (await recv.receive()).message
                    self.assertEqual(r.id, 1)
                    if mode == "provider":
                        self.assertTrue(r.result["isError"])
                    else:
                        self.assertIsInstance(r, JSONRPCError)
                self.assertEqual(api.counts["initialize"], 1)
                self.assertEqual(api.counts["access_status"], 1)

        anyio.run(run)

    def test_parallel_response_is_never_discarded(self):
        async def run():
            api = Endpoint()
            api.hold = anyio.Event()
            api.entered = anyio.Event()
            async with channel(api) as (send, recv):
                await send.send(request(1, "slow"))
                await api.entered.wait()
                api.fail = "lost"
                await send.send(request(2, "get_tool"))
                self.assertIsInstance((await recv.receive()).message, JSONRPCError)
                api.hold.set()
                self.assertEqual((await recv.receive()).message.id, 1)
            self.assertEqual(api.counts["initialize"], 1)
            self.assertEqual(api.counts["slow"], 1)

        anyio.run(run)

    def test_repeat_at_most_once(self):
        async def run():
            api = Endpoint()
            async with channel(api) as (send, recv):
                api.fail = "always"
                await send.send(request(1, "search_tools"))
                self.assertIsInstance((await recv.receive()).message, JSONRPCError)
            self.assertEqual(api.counts["search_tools"], 2)
            self.assertEqual(api.counts["initialize"], 2)

        anyio.run(run)

    def test_reused_id_does_not_reuse_old_request(self):
        async def run():
            api = Endpoint()
            async with channel(api) as (send, recv):
                for name in ("get_tool", "access_status"):
                    api.fail = "lost"
                    await send.send(request(1, name))
                    response = (await recv.receive()).message
                    self.assertEqual(response.id, 1)
                    self.assertEqual(response.result["name"], name)
                api.fail = "lost"
                await send.send(request(1, "invoke_tool"))
                self.assertIsInstance((await recv.receive()).message, JSONRPCError)
            self.assertEqual(api.counts["get_tool"], 2)
            self.assertEqual(api.counts["access_status"], 2)
            self.assertEqual(api.counts["invoke_tool"], 1)

        anyio.run(run)

    def test_changed_capabilities_fail_closed(self):
        async def run():
            api = Endpoint()
            api.protocol_change = True
            try:
                async with channel(api) as (send, recv):
                    api.fail = "lost"
                    await send.send(request(1, "search_tools"))
                    await anyio.sleep_forever()
            except* RuntimeError as exc:
                self.assertIn("previous protocol", str(flatten(exc)[0]))
            self.assertEqual(api.counts["search_tools"], 1)

        def flatten(group):
            return (
                sum((flatten(x) for x in group.exceptions), [])
                if hasattr(group, "exceptions")
                else [group]
            )

        anyio.run(run)


if __name__ == "__main__":
    unittest.main()
