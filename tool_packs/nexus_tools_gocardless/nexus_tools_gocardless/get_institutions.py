"""List GoCardless Bank Account Data institutions and supported capabilities."""

from __future__ import annotations

from typing import Any, Optional

from nexus.tool_registry import register_tool

from .client import get_client


@register_tool(
    namespace="gocardless",
    description="List supported banks, optionally filtered by country and supported account capabilities.",
    examples=[
        'load_tool("gocardless.get_institutions")(country="GB")',
        'load_tool("gocardless.get_institutions")(country="GB", pending_transactions_supported=True)',
    ],
    aliases=[],
    tool_class="read",
)
def get_institutions(
    country: Optional[str] = None,
    access_scopes_supported: Optional[bool] = None,
    account_selection_supported: Optional[bool] = None,
    business_accounts_supported: Optional[bool] = None,
    card_accounts_supported: Optional[bool] = None,
    corporate_accounts_supported: Optional[bool] = None,
    pending_transactions_supported: Optional[bool] = None,
    private_accounts_supported: Optional[bool] = None,
    read_debtor_account_supported: Optional[bool] = None,
    read_refund_account_supported: Optional[bool] = None,
    separate_continuous_history_consent_supported: Optional[bool] = None,
    ssn_verification_supported: Optional[bool] = None,
) -> Any:
    """GET /api/v2/institutions/.

    Country is an ISO 3166 two-letter code. Omitted capability filters do not
    restrict the results. Boolean filters are sent as the API's lowercase
    string values, including explicit false values.
    """
    params: dict[str, str] = {}
    if country is not None:
        if not isinstance(country, str) or len(country) != 2 or not country.isascii() or not country.isalpha():
            raise ValueError("country must be an ISO 3166 two-letter code")
        params["country"] = country.upper()

    filters = {
        "access_scopes_supported": access_scopes_supported,
        "account_selection_supported": account_selection_supported,
        "business_accounts_supported": business_accounts_supported,
        "card_accounts_supported": card_accounts_supported,
        "corporate_accounts_supported": corporate_accounts_supported,
        "pending_transactions_supported": pending_transactions_supported,
        "private_accounts_supported": private_accounts_supported,
        "read_debtor_account_supported": read_debtor_account_supported,
        "read_refund_account_supported": read_refund_account_supported,
        "separate_continuous_history_consent_supported": separate_continuous_history_consent_supported,
        "ssn_verification_supported": ssn_verification_supported,
    }
    for name, value in filters.items():
        if value is not None:
            if not isinstance(value, bool):
                raise ValueError(f"{name} must be a boolean")
            params[name] = "true" if value else "false"

    return get_client().request("GET", "institutions/", params=params)
