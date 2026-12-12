"""Separately gated proactive alerts. No caller-controlled recipient or body."""
from typing import Any
from nexus.tool_registry import register_tool
from .owner_alert_client import get_owner_alert_client


@register_tool(
    namespace="waha",
    aliases=[],
    tool_class="write",
    description="Submit a committed immutable proactive alert from explicit session=shoresy to its configured verified owner only. Caller supplies alert_id and its frozen request_id, never body or destination. Separately disabled by default. Nexus privately fetches the eligible intent, verifies both real identities and time/hash bindings, then records one attempt. Preserve IDs forever; uncertain outcomes must never be retried with another ID. Submitted means a WAHA message ID, not recipient delivery.",
    examples=['load_tool("waha.send_owner_alert")("alert-1", "alert-request-1", session="shoresy")'],
)
def send_owner_alert(alert_id: str, request_id: str, *, session: str) -> Any:
    return get_owner_alert_client(session).send(alert_id, request_id)


@register_tool(
    namespace="waha",
    aliases=[],
    tool_class="read",
    description="Read the durable local receipt for a fixed-owner proactive alert request, with explicit session=shoresy. Does not send, retry or prove recipient delivery. Receipts survive the alert gate turning off. Never use another request ID to retry uncertainty.",
    examples=['load_tool("waha.get_owner_alert_receipt")("alert-request-1", session="shoresy")'],
)
def get_owner_alert_receipt(request_id: str, *, session: str) -> Any:
    return get_owner_alert_client(session).receipt(request_id)
