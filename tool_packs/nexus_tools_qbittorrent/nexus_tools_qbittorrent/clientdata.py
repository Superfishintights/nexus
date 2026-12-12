"""qBittorrent WebUI client data."""

import json
from typing import Any

from nexus.tool_registry import register_tool

from .client import get_client


@register_tool(
    namespace="qbittorrent",
    description="Read saved WebUI client data, optionally restricted to a list of keys.",
    examples=["qbittorrent.client_data_load(['layout'])"],
    tool_class="read",
)
def client_data_load(keys: list[str] | None = None) -> Any:
    params = {"keys": json.dumps(keys)} if keys is not None else None
    return get_client().get("clientdata/load", params)


@register_tool(
    namespace="qbittorrent",
    description="Write WebUI client data for the supplied keys.",
    examples=["qbittorrent.client_data_store({'layout': 'compact'})"],
    tool_class="write",
)
def client_data_store(data: dict[str, Any]) -> Any:
    return get_client().post_json_field("clientdata/store", "data", data)
