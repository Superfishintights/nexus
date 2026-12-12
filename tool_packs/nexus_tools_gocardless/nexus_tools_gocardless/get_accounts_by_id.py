"""Read a GoCardless Bank Account Data account record."""

from __future__ import annotations

from typing import Any

from nexus.tool_registry import register_tool

from .client import get_client, path_id


@register_tool(
    namespace="gocardless",
    description="Read account metadata, including its processing status and IBAN.",
    examples=[
        'load_tool("gocardless.get_accounts_by_id")(id="00000000-0000-0000-0000-000000000000")',
    ],
    aliases=[],
    tool_class="read",
)
def get_accounts_by_id(id: str) -> Any:
    """GET /api/v2/accounts/{id}/. Use an account ID returned by a requisition."""
    return get_client().request("GET", f"accounts/{path_id(id)}/")
