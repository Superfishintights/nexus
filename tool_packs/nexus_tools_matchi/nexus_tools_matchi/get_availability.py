"""Discoverable read-only Draycott availability tool."""

from typing import Any

from nexus.tool_registry import register_tool

from . import client


@register_tool(
    namespace="matchi",
    aliases=[],
    tool_class="read",
    description="Read public Game4Padel Draycott MATCHi padel availability for one YYYY-MM-DD date, today through 14 days ahead in Europe/London. start_time and end_time are HH:MM; the whole exact duration must fit. duration is 30 to 240 minutes in 30-minute steps, default 90. Returns data.availability with provider-advertised durations, court, exact public quote or null, source URLs and fetch timestamps. data.contiguous_candidates is separate, unconfirmed and always unpriced. Unknown player count and prices stay unknown. Schedule errors raise instead of becoming empty availability. Does not book, hold, join, pay, access accounts or message anyone.",
    examples=['load_tool("matchi.get_availability")("2026-11-08", start_time="09:00", end_time="15:30", duration=90)'],
)
def get_availability(
    day: str, *, start_time: str = "00:00", end_time: str = "23:59", duration: int = 90,
) -> dict[str, Any]:
    return client.get_availability(
        day, start_time=start_time, end_time=end_time, duration=duration,
    )
