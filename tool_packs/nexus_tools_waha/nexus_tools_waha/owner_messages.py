"""Separately gated text messages to the verified owner."""
from typing import Any

from nexus.tool_registry import register_tool
from .owner_message_client import get_owner_message_client


@register_tool(
    namespace="waha",
    aliases=[],
    tool_class="write",
    description="Send text to the verified owner only. Explicitly select the configured sender session and supply a stable request_id. Disabled by default. Verifies both accounts and records one attempt. Never change IDs after an uncertain attempt. Submission does not prove delivery.",
    examples=['load_tool("waha.send_owner_message")("Requested work is complete.", "completion-1", session="notifications")'],
)
def send_owner_message(text: str, request_id: str, *, session: str) -> Any:
    return get_owner_message_client(session).send(text, request_id)


@register_tool(
    namespace="waha",
    aliases=[],
    tool_class="read",
    description="Read the local receipt for an owner message by request_id. Explicitly select the configured sender session. Receipts remain available with the message gate off. This does not send, retry or confirm delivery.",
    examples=['load_tool("waha.get_owner_message_receipt")("completion-1", session="notifications")'],
)
def get_owner_message_receipt(request_id: str, *, session: str) -> Any:
    return get_owner_message_client(session, receipt_only=True).receipt(request_id)
