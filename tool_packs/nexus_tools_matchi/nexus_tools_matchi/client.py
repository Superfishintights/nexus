"""Shared access to the reviewed, bounded public MATCHi provider."""

from typing import Any

from . import provider


def get_availability(
    day: str, *, start_time: str = "00:00", end_time: str = "23:59", duration: int = 90,
) -> dict[str, Any]:
    """Preserve provider rows, unknown prices, timestamps, and explicit errors."""
    return provider.get_draycott_availability(
        day, start_time=start_time, end_time=end_time, duration=duration,
    )
