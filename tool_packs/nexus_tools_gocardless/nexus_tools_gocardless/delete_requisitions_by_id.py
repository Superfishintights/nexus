"""gocardless tool: delete_requisitions_by_id."""

from __future__ import annotations

from typing import Any

from nexus.tool_registry import register_tool

from .client import get_client, path_id

@register_tool(
    namespace="gocardless",
    description="Delete a bank connection requisition and its end-user agreements.",
    examples=[
        'load_tool("gocardless.delete_requisitions_by_id")(id="requisition-id")',
    ],
    aliases=[],
    tool_class="destructive",
)
def delete_requisitions_by_id(id: str) -> Any:
    """Delete the requisition and its agreements with DELETE /api/v2/requisitions/{id}/."""
    return get_client().request("DELETE", f"requisitions/{path_id(id)}/")
