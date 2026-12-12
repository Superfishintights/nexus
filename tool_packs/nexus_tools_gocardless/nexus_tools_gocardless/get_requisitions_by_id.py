"""Read a GoCardless bank connection record."""

from __future__ import annotations

from typing import Any

from nexus.tool_registry import register_tool

from .client import get_client, path_id

@register_tool(
    namespace="gocardless",
    description="Read a bank connection requisition, including its consent status and account IDs.",
    examples=[
        'load_tool("gocardless.get_requisitions_by_id")(id="00000000-0000-0000-0000-000000000000")',
    ],
    aliases=[],
    tool_class="read",
)
def get_requisitions_by_id(id: str) -> Any:
    """GET /api/v2/requisitions/{id}/. Use a requisition ID, not an account ID."""
    return get_client().request("GET", f"requisitions/{path_id(id)}/")
