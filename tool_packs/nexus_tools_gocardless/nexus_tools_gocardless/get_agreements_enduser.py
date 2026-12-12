"""gocardless tool: get_agreements_enduser."""

from __future__ import annotations

from typing import Any

from nexus.tool_registry import register_tool

from .client import get_client

@register_tool(
    namespace="gocardless",
    description="List a page of the company's GoCardless end-user agreements.",
    examples=[
        'load_tool("gocardless.get_agreements_enduser")(limit=20, offset=0)',
    ],
    aliases=[],
    tool_class="read",
)
def get_agreements_enduser(limit: int = 100, offset: int = 0) -> Any:
    """Return GET /api/v2/agreements/enduser/ without changing agreements.

    The response contains count, next, previous and results. Continue with an
    increased offset to retrieve later pages.
    """
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise ValueError("limit must be an integer greater than or equal to 1")
    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        raise ValueError("offset must be an integer greater than or equal to 0")
    return get_client().request(
        "GET", "agreements/enduser/", params={"limit": limit, "offset": offset}
    )
