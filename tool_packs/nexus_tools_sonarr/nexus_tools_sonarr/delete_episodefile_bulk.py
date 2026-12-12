"""Delete explicitly selected episode files through Sonarr's bulk API."""

from __future__ import annotations

from typing import Any, Dict, Optional

from nexus.tool_registry import register_tool

from .client import episode_file_selection, get_client


@register_tool(
    namespace="sonarr",
    description="Delete selected episode files using a JSON body containing episodeFileIds. Legacy params containing episodeFileIds are supported.",
    examples=[
        'load_tool("sonarr.delete_episodefile_bulk")(body={"episodeFileIds": [123, 456]})',
    ],
    aliases=[],
)
def delete_episodefile_bulk(
    params: Optional[Dict[str, Any]] = None,
    *,
    body: Optional[Dict[str, Any]] = None,
) -> Any:
    """DELETE /api/v3/episodefile/bulk with explicit positive file IDs.

    Existing params-only callers retain their exact IDs; those IDs move into
    the JSON body required by the API. Supplying IDs in both places is rejected
    rather than guessing which deletion scope was approved.
    """
    query, payload = episode_file_selection(params, body)
    client = get_client()
    return client.delete("episodefile/bulk", params=query or None, body=payload)
