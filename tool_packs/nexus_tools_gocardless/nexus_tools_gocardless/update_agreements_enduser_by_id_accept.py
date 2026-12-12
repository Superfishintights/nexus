"""Accept a GoCardless end-user agreement through the provider API."""

from __future__ import annotations

from typing import Any

from nexus.tool_registry import register_tool

from .client import get_client, path_id


@register_tool(
    namespace="gocardless",
    description="Accept an end-user agreement and submit the supplied end-user IP address and user-agent string to GoCardless. Requires provider permission for API acceptance.",
    examples=[
        'load_tool("gocardless.update_agreements_enduser_by_id_accept")(id="00000000-0000-0000-0000-000000000000", ip_address="192.0.2.1", user_agent="ExampleBrowser/1.0")',
    ],
    aliases=[],
    tool_class="write",
)
def update_agreements_enduser_by_id_accept(
    id: str,
    ip_address: str,
    user_agent: str,
) -> Any:
    """Accept an agreement via PUT /api/v2/agreements/enduser/{id}/accept/.

    Supply the actual end user's IP address and browser user-agent string.
    This call records acceptance. Do not invent these values or call this
    operation without the end user's agreement. Some provider accounts must
    use GoCardless's hosted acceptance form instead.
    """
    if not isinstance(ip_address, str) or not ip_address.strip():
        raise ValueError("ip_address must be a non-empty string")
    if not isinstance(user_agent, str) or not user_agent.strip():
        raise ValueError("user_agent must be a non-empty string")
    return get_client().request(
        "PUT",
        f"agreements/enduser/{path_id(id)}/accept/",
        body={"ip_address": ip_address, "user_agent": user_agent},
    )
