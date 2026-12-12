"""NZBGet RSS feed operations."""

from typing import Any

from nexus.tool_registry import register_tool

from .client import get_client


@register_tool(
    namespace="nzbget",
    description="View items in a configured feed, optionally including items rejected by its filter.",
    examples=['nzbget.viewfeed(1)'],
    tool_class="read",
)
def viewfeed(feed_id: int, include_non_matching: bool = False) -> list[dict[str, Any]]:
    return get_client().call("viewfeed", [feed_id, include_non_matching])


@register_tool(
    namespace="nzbget",
    description="Fetch a configured RSS feed and queue matching downloads. A feed ID of zero fetches all feeds.",
    examples=['nzbget.fetchfeed(1)'],
    tool_class="write",
)
def fetchfeed(feed_id: int) -> bool:
    return get_client().call("fetchfeed", [feed_id])


@register_tool(
    namespace="nzbget",
    description="Preview matching feed items using the specified RSS settings. NZBGet can run configured feed extensions.",
    examples=['nzbget.previewfeed(1, "Example", "https://example.org/feed.xml")'],
    tool_class="write",
)
def previewfeed(
    feed_id: int,
    name: str,
    url: str,
    filter: str = "",
    backlog: bool = True,
    pause_nzb: bool = False,
    category: str = "",
    priority: int = 0,
    interval: int = 0,
    feed_script: str = "",
    include_non_matching: bool = False,
    cache_time_sec: int = 0,
    cache_id: str = "",
    category_source: str = "NZBFile",
) -> list[dict[str, Any]]:
    return get_client().call("previewfeed", [
        feed_id, name, url, filter, backlog, pause_nzb, category, priority,
        interval, feed_script, include_non_matching, cache_time_sec, cache_id, category_source,
    ])
