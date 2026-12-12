"""Create an end-user agreement for bank-data consent."""

from __future__ import annotations

from typing import Any, Optional

from nexus.tool_registry import register_tool

from .client import get_client


@register_tool(
    namespace="gocardless",
    description="Create a bank-data consent agreement with requested history, access duration and read scopes. Does not approve bank access for the end user.",
    examples=[
        'load_tool("gocardless.create_agreements_enduser")(institution_id="SANDBOXFINANCE_SFIN0000", max_historical_days=90, access_valid_for_days=90, access_scope=["balances", "details", "transactions"])',
    ],
    aliases=[],
    tool_class="write",
)
def create_agreements_enduser(
    institution_id: str,
    max_historical_days: Optional[int] = None,
    access_valid_for_days: Optional[int] = None,
    access_scope: Optional[list[str]] = None,
    reconfirmation: Optional[bool] = None,
) -> Any:
    """POST /api/v2/agreements/enduser/.

    Omitted optional values use provider defaults. The schema permits 1 to 730
    days, but the institution can impose lower limits. Reconfirmation requires
    provider and institution support. The agreement still requires end-user
    bank approval through a requisition before account data is available.
    """
    if not isinstance(institution_id, str) or not institution_id.strip():
        raise ValueError("institution_id must be a non-empty string")

    body: dict[str, Any] = {"institution_id": institution_id}
    for name, value in (
        ("max_historical_days", max_historical_days),
        ("access_valid_for_days", access_valid_for_days),
    ):
        if value is not None:
            if type(value) is not int or not 1 <= value <= 730:
                raise ValueError(f"{name} must be an integer from 1 to 730")
            body[name] = value

    if access_scope is not None:
        allowed = {"balances", "details", "transactions"}
        if (
            not isinstance(access_scope, list)
            or not access_scope
            or any(not isinstance(scope, str) or scope not in allowed for scope in access_scope)
        ):
            raise ValueError("access_scope must be a non-empty list of balances, details or transactions")
        body["access_scope"] = access_scope
    if reconfirmation is not None:
        if not isinstance(reconfirmation, bool):
            raise ValueError("reconfirmation must be a boolean")
        body["reconfirmation"] = reconfirmation

    return get_client().request("POST", "agreements/enduser/", body=body)
