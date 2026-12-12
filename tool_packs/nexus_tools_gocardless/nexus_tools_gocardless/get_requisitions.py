"""List GoCardless bank connection requisitions."""

from __future__ import annotations

from typing import Any

from nexus.tool_registry import register_tool

from .client import get_client


@register_tool(
    namespace="gocardless",
    description="List bank connection requisitions belonging to the company, with pagination.",
    examples=[
        'load_tool("gocardless.get_requisitions")(limit=100, offset=0)',
    ],
    aliases=[],
    tool_class="read",
)
def get_requisitions(limit: int = 100, offset: int = 0) -> Any:
    """GET /api/v2/requisitions/. Return the provider's paginated connection list."""
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise ValueError("limit must be an integer of at least 1")
    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        raise ValueError("offset must be a non-negative integer")
    return get_client().request(
        "GET", "requisitions/", params={"limit": limit, "offset": offset}
    )
