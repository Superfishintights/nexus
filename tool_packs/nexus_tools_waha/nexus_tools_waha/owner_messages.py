"""Explicit, separately gated messages to the configured personal owner only."""
from typing import Any

from nexus.tool_registry import register_tool
from .owner_message_client import get_owner_message_client


@register_tool(
    namespace="waha",
    aliases=[],
    tool_class="write",
    description="Send caller-supplied text from explicit session=shoresy to its configured verified personal owner only. No recipient parameter. Requires the separate owner-message gate, bounded text and a stable unique request_id. Verifies both real accounts and records one durable attempt. Preserve IDs after uncertainty and reconcile instead of retrying with another ID. Submitted means WAHA accepted a message ID, not recipient delivery. Does not enable general Shoresy sending, incoming replies or phone-assistant alerts.",
    examples=['load_tool("waha.send_owner_message")("Requested work is complete.", "completion-1", session="shoresy")'],
)
def send_owner_message(text: str, request_id: str, *, session: str) -> Any:
    return get_owner_message_client(session).send(text, request_id)


@register_tool(
    namespace="waha",
    aliases=[],
    tool_class="read",
    description="Read the durable local receipt for an explicit fixed-owner message request with session=shoresy. Does not send, retry or prove recipient delivery. Works without WAHA network access and survives disabling the owner-message gate while its private configuration and ledger remain present. Never change request IDs to work around an uncertain outcome.",
    examples=['load_tool("waha.get_owner_message_receipt")("completion-1", session="shoresy")'],
)
def get_owner_message_receipt(request_id: str, *, session: str) -> Any:
    return get_owner_message_client(session, receipt_only=True).receipt(request_id)
