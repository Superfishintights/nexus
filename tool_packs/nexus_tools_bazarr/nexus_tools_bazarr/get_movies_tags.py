"""Bazarr tool: get_movies_tags."""

from __future__ import annotations

from typing import Any, Dict, Optional

from nexus.tool_registry import register_tool

from .client import get_client


@register_tool(
    namespace="bazarr",
    description="List distinct tags assigned to movies.",
    examples=[
        "load_tool(\"bazarr.get_movies_tags\")(...)",
    ],
    aliases=[],
)
def get_movies_tags(params: Optional[Dict[str, Any]] = None) -> Any:
    """GET /movies/tags."""
    client = get_client()
    return client.get('movies/tags', params=params)
