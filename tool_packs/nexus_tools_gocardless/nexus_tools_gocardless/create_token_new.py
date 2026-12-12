"""Obtain GoCardless authentication through the private shared client."""

from __future__ import annotations

from typing import Any

from nexus.tool_registry import register_tool

from .client import get_client


@register_tool(
    namespace="gocardless",
    description="Obtain a new GoCardless access and refresh token pair internally and return authentication status without tokens.",
    examples=[
        'load_tool("gocardless.create_token_new")()',
    ],
    aliases=[],
    tool_class="admin",
)
def create_token_new() -> dict[str, Any]:
    """POST /api/v2/token/new/ using configured private credentials.

    The shared client retains tokens internally. The result contains only
    authentication status and expiry information, never tokens or secrets.
    Normal read tools authenticate automatically and do not require this call.
    """
    return get_client().authenticate(force_new=True)
