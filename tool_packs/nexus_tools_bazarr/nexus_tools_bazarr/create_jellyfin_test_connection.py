"""Bazarr tool: create_jellyfin_test_connection."""

from __future__ import annotations

from typing import Any, Dict, Optional

from nexus.tool_registry import register_tool

from .client import get_client


@register_tool(
    namespace="bazarr",
    description="Test a Jellyfin connection. Supply the Jellyfin url and apikey in the body.",
    examples=[
        "load_tool(\"bazarr.create_jellyfin_test_connection\")(...)",
    ],
    aliases=[],
)
def create_jellyfin_test_connection(params: Optional[Dict[str, Any]] = None, body: Optional[Any] = None) -> Any:
    """POST /jellyfin/test-connection."""
    client = get_client()
    return client.post('jellyfin/test-connection', body=body, params=params)
