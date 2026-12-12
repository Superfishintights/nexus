"""Create a GoCardless bank authorisation requisition."""

from __future__ import annotations

from typing import Any, Optional
from urllib.parse import urlsplit
from uuid import UUID

from nexus.tool_registry import register_tool

from .client import get_client


@register_tool(
    namespace="gocardless",
    description="Create a bank connection requisition and return its authorisation link. This changes consent-management records and requires the end user to approve bank access.",
    examples=[
        'load_tool("gocardless.create_requisitions")(institution_id="SANDBOXFINANCE_SFIN0000", redirect="https://example.com/callback")',
    ],
    aliases=[],
    tool_class="write",
)
def create_requisitions(
    institution_id: str,
    redirect: Optional[str],
    agreement: Optional[str] = None,
    reference: Optional[str] = None,
    user_language: Optional[str] = None,
    ssn: Optional[str] = None,
    account_selection: Optional[bool] = None,
    redirect_immediate: Optional[bool] = None,
) -> Any:
    """POST /api/v2/requisitions/.

    The response includes the bank authorisation link. Creation does not complete
    bank consent. ``redirect`` is required but can be null as allowed by the API
    schema. Optional fields are omitted when unset. Enable ``account_selection``
    only for institutions that support it. ``reference`` identifies the end user,
    and ``ssn`` sends an optional identity value to GoCardless for bank ownership
    verification. Supply those fields only when needed for the requested consent.
    """
    if not isinstance(institution_id, str) or not institution_id:
        raise ValueError("institution_id must be a non-empty string")
    if redirect is not None:
        if not isinstance(redirect, str) or not 1 <= len(redirect) <= 1024:
            raise ValueError("redirect must be null or a URI of 1 to 1024 characters")
        if not urlsplit(redirect).scheme:
            raise ValueError("redirect must have a URI scheme")
    if agreement is not None:
        if not isinstance(agreement, str):
            raise ValueError("agreement must be a UUID string")
        try:
            UUID(agreement)
        except ValueError as exc:
            raise ValueError("agreement must be a UUID string") from exc
    for name, value, minimum, maximum in (
        ("reference", reference, 1, 256),
        ("user_language", user_language, 1, 5),
        ("ssn", ssn, 0, 64),
    ):
        if value is not None and (
            not isinstance(value, str) or not minimum <= len(value) <= maximum
        ):
            raise ValueError(f"{name} must be a string of {minimum} to {maximum} characters")
    for name, value in (
        ("account_selection", account_selection),
        ("redirect_immediate", redirect_immediate),
    ):
        if value is not None and not isinstance(value, bool):
            raise ValueError(f"{name} must be a boolean")

    body = {"institution_id": institution_id, "redirect": redirect}
    body.update(
        {
            name: value
            for name, value in {
                "agreement": agreement,
                "reference": reference,
                "user_language": user_language,
                "ssn": ssn,
                "account_selection": account_selection,
                "redirect_immediate": redirect_immediate,
            }.items()
            if value is not None
        }
    )
    return get_client().request("POST", "requisitions/", body=body)
