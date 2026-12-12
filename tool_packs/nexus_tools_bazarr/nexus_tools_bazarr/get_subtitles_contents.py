"""Bazarr tool: get_subtitles_contents."""

from __future__ import annotations

from typing import Any, Dict, Optional

from nexus.tool_registry import register_tool

from .client import get_client


@register_tool(
    namespace="bazarr",
    description="Read subtitle cues and times. Pass the subtitle file path as subtitlePath.",
    examples=[
        "load_tool(\"bazarr.get_subtitles_contents\")(...)",
    ],
    aliases=[],
)
def get_subtitles_contents(params: Optional[Dict[str, Any]] = None) -> Any:
    """GET /subtitles/contents."""
    client = get_client()
    return client.get('subtitles/contents', params=params)
