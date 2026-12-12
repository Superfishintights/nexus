"""Read bank-provided account details through GoCardless Bank Account Data."""

from __future__ import annotations

from typing import Any

from nexus.tool_registry import register_tool

from .client import get_client, path_id


@register_tool(
    namespace="gocardless",
    description="Read bank-provided account details for an authorised account.",
    examples=[
        'load_tool("gocardless.get_accounts_by_id_details")(id="account-uuid")',
    ],
    aliases=[],
    tool_class="read",
)
def get_accounts_by_id_details(id: str) -> Any:
    """GET /api/v2/accounts/{id}/details/ using an account ID from a requisition.

    Requires valid bank consent. Returned details depend on the institution and
    may include the account name, currency, account number, IBAN and owner name.
    """
    return get_client().request("GET", f"accounts/{path_id(id)}/details/")
