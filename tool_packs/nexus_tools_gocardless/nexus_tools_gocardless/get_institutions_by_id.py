"""gocardless tool: get_institutions_by_id."""

from __future__ import annotations

from typing import Any

from nexus.tool_registry import register_tool

from .client import get_client, path_id

@register_tool(
    namespace="gocardless",
    description="Retrieve a supported bank institution and its account-data capabilities.",
    examples=[
        'load_tool("gocardless.get_institutions_by_id")("N26_NTSBDEB1")',
    ],
    aliases=[],
    tool_class="read",
)
def get_institutions_by_id(id: str) -> Any:
    """GET /api/v2/institutions/{id}/ using the provider's institution ID."""
    return get_client().request("GET", f"institutions/{path_id(id)}/")
