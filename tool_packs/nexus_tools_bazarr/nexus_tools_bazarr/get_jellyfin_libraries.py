"""Bazarr tool: get_jellyfin_libraries."""

from __future__ import annotations

from typing import Any, Dict, Optional

from nexus.tool_registry import register_tool

from .client import get_client


@register_tool(
    namespace="bazarr",
    description="List the movie and series libraries available to Bazarr on Jellyfin.",
    examples=[
        "load_tool(\"bazarr.get_jellyfin_libraries\")(...)",
    ],
    aliases=[],
)
def get_jellyfin_libraries(params: Optional[Dict[str, Any]] = None) -> Any:
    """GET /jellyfin/libraries."""
    client = get_client()
    return client.get('jellyfin/libraries', params=params)
