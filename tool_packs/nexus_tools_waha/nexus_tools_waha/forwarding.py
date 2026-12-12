"""Native WhatsApp message forwarding through WAHA."""

from __future__ import annotations

import re
from typing import Any, Optional

from nexus.tool_registry import register_tool

from .api import _validate_chat_id, _validate_message_id
from .client import get_client
from .extras import _get_message_in_chat


@register_tool(
    namespace="waha",
    aliases=[],
    description="Forward one existing WhatsApp message with the native Forwarded label. Verify the source message and exact destination first. A timeout is uncertain: inspect destination readback before retrying. Requires GOWS 2026.9.2 or another engine with native forwarding support.",
    examples=['load_tool("waha.forward_message")("447700900123@c.us", "false_447700900123@c.us_ABC", "447700900456@c.us")'],
    tool_class="write",
)
def forward_message(
    source_chat_id: str,
    message_id: str,
    chat_id: str,
    session: str = "default",
    *,
    outgoing_id: Optional[str] = None,
) -> Any:
    """Fetch the source from its exact chat, then forward that stored message.

    The native endpoint copies the original content and forwarding metadata.
    It does not recreate a text message. Archived-only or unsupported message
    types fail without falling back to copying their text. outgoing_id is an
    optional raw alphanumeric stanza ID for precise readback, not a retry
    guarantee. Do not supply a complete serialized WhatsApp message ID.
    """
    source_chat_id = _validate_chat_id(source_chat_id)
    chat_id = _validate_chat_id(chat_id)
    message_id = _validate_message_id(message_id)
    if outgoing_id is not None and (
        not isinstance(outgoing_id, str) or not re.fullmatch(r"[A-Za-z0-9]{1,128}", outgoing_id)
    ):
        raise ValueError("outgoing_id must be a raw alphanumeric stanza ID of 1-128 characters")
    client = get_client(session)
    source = _get_message_in_chat(client, source_chat_id, message_id, session)
    native_id = _validate_message_id(source["id"])
    body = {"session": session, "chatId": chat_id, "messageId": native_id}
    if outgoing_id is not None:
        body["id"] = outgoing_id
    return client.post("/api/forwardMessage", body)
