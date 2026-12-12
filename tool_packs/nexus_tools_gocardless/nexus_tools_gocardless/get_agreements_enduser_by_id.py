"""gocardless tool: get_agreements_enduser_by_id."""

from __future__ import annotations

from typing import Any

from nexus.tool_registry import register_tool

from .client import get_client, path_id

@register_tool(
    namespace="gocardless",
    description="Retrieve an existing bank-data end-user agreement by its UUID.",
    examples=[
        'load_tool("gocardless.get_agreements_enduser_by_id")(id="3fa85f64-5717-4562-b3fc-2c963f66afa6")',
    ],
    aliases=[],
    tool_class="read",
)
def get_agreements_enduser_by_id(id: str) -> Any:
    """Read the agreement's consent scope, access duration and acceptance details.

    The id is the UUID returned when the end-user agreement was created.
    This operation does not create, accept or renew bank consent.
    """
    return get_client().request("GET", f"agreements/enduser/{path_id(id)}/")
