"""Read balances for an account authorised through GoCardless."""

from __future__ import annotations

from typing import Any

from nexus.tool_registry import register_tool

from .client import get_client, path_id


@register_tool(
    namespace="gocardless",
    description="Retrieve balances for a connected bank account. Requires current bank consent.",
    examples=[
        'load_tool("gocardless.get_accounts_by_id_balances")(id="account-uuid")',
    ],
    aliases=[],
    tool_class="read",
)
def get_accounts_by_id_balances(id: str) -> Any:
    """GET /api/v2/accounts/{id}/balances/ using the account ID from a requisition."""
    return get_client().request("GET", f"accounts/{path_id(id)}/balances/")
