"""gocardless tool: get_agreements_enduser_by_id_reconfirm."""

from __future__ import annotations

from typing import Any

from nexus.tool_registry import register_tool

from .client import get_client, path_id

@register_tool(
    namespace="gocardless",
    description="Retrieve reconfirmation details for an existing end-user agreement.",
    examples=[
        'load_tool("gocardless.get_agreements_enduser_by_id_reconfirm")("272785d5-de45-4efb-aa1a-f8157ffa9494")',
    ],
    aliases=[],
    tool_class="read",
)
def get_agreements_enduser_by_id_reconfirm(id: str) -> Any:
    """Read reconfirmation details without creating or accepting a reconfirmation.

    The provider requires reconfirmation to be enabled for the agreement and
    developer account. ``id`` identifies the existing end-user agreement.
    """
    return get_client().request("GET", f"agreements/enduser/{path_id(id)}/reconfirm/")
