"""Delete explicitly selected movie files through Radarr's bulk API."""

from __future__ import annotations

from typing import Any, Dict, Optional

from nexus.tool_registry import register_tool

from .client import get_client


@register_tool(
    namespace="radarr",
    description="Delete selected movie files using a JSON body containing movieFileIds. Legacy params containing movieFileIds are supported.",
    examples=[
        'load_tool("radarr.delete_moviefile_bulk")(body={"movieFileIds": [123, 456]})',
    ],
    aliases=[],
)
def delete_moviefile_bulk(
    params: Optional[Dict[str, Any]] = None,
    *,
    body: Optional[Dict[str, Any]] = None,
) -> Any:
    """DELETE /api/v3/moviefile/bulk with explicit positive file IDs.

    Existing params-only callers retain their exact IDs; those IDs move into
    the JSON body required by the API. Supplying IDs in both places is rejected
    rather than guessing which deletion scope was approved.
    """
    if params is not None and not isinstance(params, dict):
        raise ValueError("params must be an object")
    if body is not None and not isinstance(body, dict):
        raise ValueError("body must be an object")
    query = dict(params or {})
    payload = dict(body or {})
    if "movieFileIds" in query:
        if body is not None:
            raise ValueError("Supply movieFileIds in body or legacy params, not both")
        payload["movieFileIds"] = query.pop("movieFileIds")
    ids = payload.get("movieFileIds")
    if not isinstance(ids, list) or not ids or any(type(value) is not int or value <= 0 for value in ids):
        raise ValueError("movieFileIds must be a non-empty list of positive integer file IDs")
    client = get_client()
    return client.delete("moviefile/bulk", params=query or None, body=payload)
