"""Create a reconfirmation request for an existing end-user agreement."""

from __future__ import annotations

from typing import Any, Optional
from urllib.parse import urlsplit

from nexus.tool_registry import register_tool

from .client import get_client, path_id


@register_tool(
    namespace="gocardless",
    description="Create a consent reconfirmation request for an existing end-user agreement, optionally overriding its redirect URI.",
    examples=[
        'load_tool("gocardless.create_agreements_enduser_by_id_reconfirm")(id="3fa85f64-5717-4562-b3fc-2c963f66afa6")',
    ],
    aliases=[],
    tool_class="write",
)
def create_agreements_enduser_by_id_reconfirm(
    id: str, redirect: Optional[str] = None
) -> Any:
    """POST /api/v2/agreements/enduser/{id}/reconfirm/.

    Creates a reconfirmation request for consent that supports reconfirmation.
    The returned link requires the end user's approval. The provider can reject
    agreements that are ineligible, expired, or have no linked accounts.
    If supplied, redirect replaces the requisition's redirect URI for this flow.
    """
    body: dict[str, Any] = {}
    if redirect is not None:
        if not isinstance(redirect, str) or len(redirect) > 1024:
            raise ValueError("redirect must be a URI of at most 1024 characters")
        if not urlsplit(redirect).scheme:
            raise ValueError("redirect must be an absolute URI")
        body["redirect"] = redirect
    return get_client().request(
        "POST", f"agreements/enduser/{path_id(id)}/reconfirm/", body=body
    )
