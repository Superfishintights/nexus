"""gocardless tool: get_accounts_by_id_transactions."""

from __future__ import annotations

from datetime import date
from typing import Any, Optional

from nexus.tool_registry import register_tool

from .client import get_client, path_id

@register_tool(
    namespace="gocardless",
    description="Read booked and pending transactions for a connected bank account, optionally filtered by date.",
    examples=[
        'load_tool("gocardless.get_accounts_by_id_transactions")(id="3fa85f64-5717-4562-b3fc-2c963f66afa6", date_from="2026-01-01", date_to="2026-01-31")',
    ],
    aliases=[],
    tool_class="read",
)
def get_accounts_by_id_transactions(
    id: str,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
) -> Any:
    """Read account transactions in the provider's Berlin Group PSD2 format.

    Dates must use YYYY-MM-DD. Available history depends on the bank and the
    active consent. The response can include booked and pending transactions
    and the provider's last_updated timestamp.
    """
    params: dict[str, str] = {}
    parsed_dates: dict[str, date] = {}
    for name, value in (("date_from", date_from), ("date_to", date_to)):
        if value is None:
            continue
        try:
            parsed = date.fromisoformat(value)
        except (TypeError, ValueError):
            raise ValueError(f"{name} must be a valid YYYY-MM-DD date") from None
        if parsed.isoformat() != value:
            raise ValueError(f"{name} must use YYYY-MM-DD format")
        params[name] = value
        parsed_dates[name] = parsed
    if (
        date_from is not None
        and date_to is not None
        and parsed_dates["date_from"] > parsed_dates["date_to"]
    ):
        raise ValueError("date_from must be on or before date_to")
    endpoint = f"accounts/{path_id(id)}/transactions/"
    return get_client().request("GET", endpoint, params=params or None)
