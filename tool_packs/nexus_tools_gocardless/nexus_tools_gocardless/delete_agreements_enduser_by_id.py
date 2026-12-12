"""Delete a GoCardless Bank Account Data end-user agreement."""

from __future__ import annotations

from typing import Any

from nexus.tool_registry import register_tool

from .client import get_client, path_id


@register_tool(
    namespace="gocardless",
    description="Delete an end-user agreement by ID. This removes the consent agreement record.",
    examples=[
        'load_tool("gocardless.delete_agreements_enduser_by_id")(id="fa176fc4-751c-47b3-9129-0209a45d3bc4")',
    ],
    aliases=[],
    tool_class="destructive",
)
def delete_agreements_enduser_by_id(id: str) -> Any:
    """DELETE /api/v2/agreements/enduser/{id}/. Return the provider's deletion result."""
    return get_client().request("DELETE", f"agreements/enduser/{path_id(id)}/")
