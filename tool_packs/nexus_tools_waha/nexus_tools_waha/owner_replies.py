"""Explicit, disabled-by-default Shoresy replies to the configured owner only."""
from typing import Any

from nexus.tool_registry import register_tool

from .client import get_owner_reply_client


@register_tool(
    namespace="waha",
    aliases=[],
    tool_class="write",
    description="Submit one quoted text reply from explicit session=shoresy to its configured verified owner, bound to a live incoming owner message and stable request_id. Separately disabled by default. Existing Shoresy tools remain read-only. No arbitrary recipient. Preserve the same request_id forever; never retry uncertain outcomes with another ID. Submitted means WAHA returned a message ID, not delivery confirmation.",
    examples=['load_tool("waha.send_owner_reply")("false_447700900123@c.us_ABC", "Approved reply", "outbox-1", session="shoresy")'],
)
def send_owner_reply(origin_message_id: str, text: str, request_id: str, *, session: str) -> Any:
    return get_owner_reply_client(session).send(origin_message_id, text, request_id)


@register_tool(
    namespace="waha",
    aliases=[],
    tool_class="read",
    description="Read the durable local receipt for a stable Shoresy owner-reply request_id. Requires explicit session=shoresy. Returns disabled, not_found, submitted or uncertain. Does not send, retry or establish recipient delivery. Never use another request ID to retry an uncertain send.",
    examples=['load_tool("waha.get_owner_reply_receipt")("outbox-1", session="shoresy")'],
)
def get_owner_reply_receipt(request_id: str, *, session: str) -> Any:
    return get_owner_reply_client(session).receipt(request_id)
