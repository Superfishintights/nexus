"""Separately gated owner alerts from immutable intents."""
from typing import Any
from nexus.tool_registry import register_tool
from .owner_alert_client import get_owner_alert_client


@register_tool(
    namespace="waha",
    aliases=[],
    tool_class="write",
    description="Submit an eligible alert to the verified owner. Explicitly select the configured sender session and supply only the committed alert_id and request_id. Disabled by default. Checks the intent, time window and both accounts before recording one attempt. Never change IDs after an uncertain attempt. Submission does not prove delivery.",
    examples=['load_tool("waha.send_owner_alert")("alert-1", "alert-request-1", session="notifications")'],
)
def send_owner_alert(alert_id: str, request_id: str, *, session: str) -> Any:
    return get_owner_alert_client(session).send(alert_id, request_id)


@register_tool(
    namespace="waha",
    aliases=[],
    tool_class="read",
    description="Read the local receipt for an owner alert by request_id. Explicitly select the configured sender session. Receipts remain available with the alert gate off. This does not send, retry or confirm delivery.",
    examples=['load_tool("waha.get_owner_alert_receipt")("alert-request-1", session="notifications")'],
)
def get_owner_alert_receipt(request_id: str, *, session: str) -> Any:
    return get_owner_alert_client(session).receipt(request_id)
