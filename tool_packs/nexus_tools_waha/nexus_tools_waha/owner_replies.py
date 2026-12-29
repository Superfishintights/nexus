"""Separately gated replies to verified incoming owner messages."""
from typing import Any

from nexus.tool_registry import register_tool

from .client import get_owner_reply_client


@register_tool(
    namespace="waha",
    aliases=[],
    tool_class="write",
    description="Send one quoted text reply to the verified owner. Supply the configured sender session explicitly, an incoming owner message ID and a stable request_id. Disabled by default. General access stays read-only. Never change IDs after an uncertain attempt. Submission does not prove delivery.",
    examples=['load_tool("waha.send_owner_reply")("false_447700900123@c.us_ABC", "Approved reply", "outbox-1", session="notifications")'],
)
def send_owner_reply(origin_message_id: str, text: str, request_id: str, *, session: str) -> Any:
    return get_owner_reply_client(session).send(origin_message_id, text, request_id)


@register_tool(
    namespace="waha",
    aliases=[],
    tool_class="read",
    description="Read a local owner reply receipt by request_id. Explicitly select the configured sender session. A disabled gate hides prior receipts. This does not send, retry or confirm delivery.",
    examples=['load_tool("waha.get_owner_reply_receipt")("outbox-1", session="notifications")'],
)
def get_owner_reply_receipt(request_id: str, *, session: str) -> Any:
    return get_owner_reply_client(session).receipt(request_id)
