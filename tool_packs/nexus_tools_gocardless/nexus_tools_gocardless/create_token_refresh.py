"""Refresh GoCardless authentication without exposing tokens."""

from __future__ import annotations

from typing import Any

from nexus.tool_registry import register_tool

from .client import get_client


@register_tool(
    namespace="gocardless",
    description="Refresh the internally managed GoCardless access token and return token-free authentication status.",
    examples=[
        'load_tool("gocardless.create_token_refresh")()',
    ],
    aliases=[],
    tool_class="admin",
)
def create_token_refresh() -> dict[str, Any]:
    """Use POST /api/v2/token/refresh/ through the shared authentication client.

    Credentials and refresh tokens stay inside the client. If a usable refresh
    token is unavailable, the client obtains authentication from the configured
    developer credentials. The result contains status and expiry information.
    """
    return get_client().authenticate(refresh=True)
