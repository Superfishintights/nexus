"""Bazarr tool: get_series_tags."""

from __future__ import annotations

from typing import Any, Dict, Optional

from nexus.tool_registry import register_tool

from .client import get_client


@register_tool(
    namespace="bazarr",
    description="List distinct tags assigned to series.",
    examples=[
        "load_tool(\"bazarr.get_series_tags\")(...)",
    ],
    aliases=[],
)
def get_series_tags(params: Optional[Dict[str, Any]] = None) -> Any:
    """GET /series/tags."""
    client = get_client()
    return client.get('series/tags', params=params)
