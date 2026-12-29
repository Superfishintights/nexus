"""Bounded, anonymous, read-only Draycott MATCHi schedule lookup.

Run with ``python -m nexus_tools_matchi.provider YYYY-MM-DD --start 09:00 --end 13:00``.
Publicly advertised durations and composed free windows remain separate.
"""
from __future__ import annotations

import argparse
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from html.parser import HTMLParser
import json
import re
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit
from zoneinfo import ZoneInfo

import requests

BASE_URL = "https://www.matchi.se"
FACILITY_ID = "2669"
FACILITY_URL = BASE_URL + "/facilities/game4padeldraycott?lang=en_US"
LONDON = ZoneInfo("Europe/London")
MAX_LOOKAHEAD_DAYS = 14
MAX_PRICED_SLOTS = 24
NOTICE = (
    "Public schedule only. Prices are unknown unless the public price endpoint returns them. "
    "Contiguous candidates are not confirmed booking durations. Booking requires MATCHi sign-in."
)


class MatchiUnavailableError(RuntimeError):
    """The public response cannot safely establish this schedule."""


class _ScheduleParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.table_seen = False
        self.links: list[str] = []
        self.free: list[dict[str, str]] = []
        self.table_depth = 0
        self.schedule_depth: int | None = None
        self.ul_depth = 0
        self.sport_tabs_depth: int | None = None
        self.active_tab = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        data = {k: v or "" for k, v in attrs}
        if tag == "table":
            self.table_depth += 1
            if data.get("id") == "schedule-table":
                self.table_seen = True
                self.schedule_depth = self.table_depth
        if tag == "ul":
            self.ul_depth += 1
            if data.get("id") == "sportTabs":
                self.sport_tabs_depth = self.ul_depth
        if tag == "li" and self.sport_tabs_depth is not None:
            self.active_tab = "active" in data.get("class", "").split()
        if tag == "a" and data.get("href") and self.active_tab:
            self.links.append(data["href"])
        classes = data.get("class", "").split()
        if tag == "td" and self.schedule_depth is not None and "slot" in classes and "free" in classes:
            self.free.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "table":
            if self.table_depth == self.schedule_depth:
                self.schedule_depth = None
            self.table_depth = max(0, self.table_depth - 1)
        if tag == "ul":
            if self.ul_depth == self.sport_tabs_depth:
                self.sport_tabs_depth = None
                self.active_tab = False
            self.ul_depth = max(0, self.ul_depth - 1)
        if tag == "li":
            self.active_tab = False


def _clock(value: str) -> int:
    if not isinstance(value, str) or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", value):
        raise ValueError("Times must use HH:MM in Europe/London")
    hour, minute = map(int, value.split(":"))
    return hour * 60 + minute


def _validate(day: str, start_time: str, end_time: str, duration: int) -> tuple[date, int, int]:
    parsed = date.fromisoformat(day)
    if parsed.isoformat() != day:
        raise ValueError("Date must use YYYY-MM-DD")
    start, end = _clock(start_time), _clock(end_time)
    if start >= end:
        raise ValueError("The end time must follow the start time on the same day")
    if type(duration) is not int or not 30 <= duration <= 240 or duration % 30:
        raise ValueError("Duration must be 30 to 240 minutes in 30-minute steps")
    return parsed, start, end


def _source_url(day: str) -> str:
    return BASE_URL + "/book/schedule?" + urlencode({
        "facilityId": FACILITY_ID, "date": day, "sport": 5, "lang": "en_US",
    })


def _local(day: date, minute: int) -> datetime:
    value = datetime.combine(day, datetime.min.time()) + timedelta(minutes=minute)
    # Use displayed local labels. Observed mobile epoch IDs differ by one hour
    # from those labels when interpreted in Europe/London.
    local = value.replace(tzinfo=LONDON)
    if local.astimezone(timezone.utc).astimezone(LONDON).replace(tzinfo=None) != value:
        raise MatchiUnavailableError("The public schedule contains a nonexistent London time")
    if local.utcoffset() != value.replace(tzinfo=LONDON, fold=1).utcoffset():
        raise MatchiUnavailableError("The public schedule contains an ambiguous London time")
    return local


def parse_schedule(
    html: str, *, day: str, start_time: str = "00:00", end_time: str = "23:59",
    duration: int = 90, fetched_at: str | None = None,
) -> dict[str, Any]:
    """Parse only free slots the public schedule explicitly labels Available.

    The advertised minimum duration is a confirmed public listing, not a hold
    or a promise that checkout will succeed. Never extend it in availability.
    """
    parsed_day, window_start, window_end = _validate(day, start_time, end_time, duration)
    parser = _ScheduleParser()
    parser.feed(html)
    matching_link = any(
        parse_qs(urlsplit(link).query).get("facilityId") == [FACILITY_ID]
        and parse_qs(urlsplit(link).query).get("date") == [day]
        and parse_qs(urlsplit(link).query).get("sport") == ["5"]
        for link in parser.links
    )
    if not parser.table_seen or not matching_link:
        raise MatchiUnavailableError("MATCHi did not return the requested Draycott padel schedule and date")
    fetched_at = fetched_at or datetime.now(timezone.utc).isoformat()
    advertised: dict[str, list[tuple[int, int, str, int]]] = {}
    for cell in parser.free:
        parts = [p.strip() for p in re.split(r"<br\s*/?>", cell.get("title", ""), flags=re.I)]
        if len(parts) != 3 or parts[0] != "Available" or not parts[1]:
            raise MatchiUnavailableError("MATCHi free-slot labels changed")
        match = re.fullmatch(r"(\d{2}:\d{2})\s*-\s*(\d{2}:\d{2})", parts[2])
        try:
            if not match:
                raise ValueError("Missing interval")
            start, end = _clock(match[1]), _clock(match[2])
            minimum = int(cell["data-slot-min-duration"])
            step = int(cell["data-slot-duration"])
            if (end <= start or end - start != minimum or step <= 0
                    or minimum % step or not cell.get("slotid")
                    or cell.get("data-slot-can-start") != "true"):
                raise ValueError("Inconsistent free slot")
        except (KeyError, ValueError) as exc:
            raise MatchiUnavailableError("MATCHi free-slot duration or identifiers changed") from exc
        advertised.setdefault(parts[1], []).append((start, end, cell["slotid"], step))

    confirmed: list[dict[str, Any]] = []
    candidates: list[dict[str, Any]] = []
    for court, intervals in sorted(advertised.items()):
        intervals = sorted(set(intervals))
        for start, end, slot_id, step in intervals:
            target = start + duration
            if start < window_start or target > window_end or duration < end - start or duration % step:
                continue
            is_advertised = target == end
            evidence = [slot_id]
            coverage_end = end
            if not is_advertised:
                for next_start, next_end, next_id, _ in intervals:
                    if next_start > coverage_end:
                        break
                    if next_start >= start and next_end > coverage_end:
                        coverage_end = next_end
                        evidence.append(next_id)
                    if coverage_end >= target:
                        break
                if coverage_end < target:
                    continue
            starts_at, ends_at = _local(parsed_day, start), _local(parsed_day, target)
            slot = {
                "resource_id": "matchi:2669:" + re.sub(r"[^a-z0-9]+", "-", court.lower()).strip("-"),
                "resource_name": court, "start_date": day,
                "start_time": starts_at.strftime("%H:%M:%S"), "duration": duration,
                "starts_at": starts_at.isoformat(), "ends_at": ends_at.isoformat(),
                "price": None, "currency": "GBP", "price_status": "unavailable",
                "court_format": "unknown", "player_count": None,
                "provider": "matchi", "source_url": _source_url(day),
                "booking_url": FACILITY_URL, "fetched_at": fetched_at, "timezone": "Europe/London",
                "slot_id": slot_id, "evidence_slot_ids": evidence,
                "booking_duration_confirmed": is_advertised,
                "availability_status": "advertised_duration" if is_advertised else "contiguous_candidate",
            }
            (confirmed if is_advertised else candidates).append(slot)

    def rows(slots: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [{
            "venue": {"tenant_id": "matchi:game4padeldraycott", "name": "Game4Padel Draycott Sports Centre", "currency": "GBP"},
            "date": day, "slots": sorted(slots, key=lambda s: (s["start_time"], s["resource_name"])),
            "provider": "matchi", "source_url": _source_url(day), "fetched_at": fetched_at,
            "timezone": "Europe/London",
        }]

    return {
        "ok": True, "action": "availability",
        "data": {"availability": rows(confirmed), "contiguous_candidates": rows(candidates)},
        "meta": {
            "provider": "matchi", "date": day, "start_time": start_time, "end_time": end_time,
            "duration_minutes": duration, "timezone": "Europe/London", "fetched_at": fetched_at,
            "source_url": _source_url(day), "price_status": "unavailable",
            "advertised_count": len(confirmed), "candidate_count": len(candidates),
            "notice": NOTICE, "read_only": True,
        },
    }


def _public_get(path: str, params: Any) -> requests.Response:
    response = requests.get(BASE_URL + path, params=params, timeout=20, allow_redirects=False,
                            headers={"Accept": "application/json" if "Prices" in path else "text/html",
                                     "User-Agent": "nexus-matchi-readonly/0.1"})
    if response.is_redirect or response.status_code in {401, 403, 429}:
        raise MatchiUnavailableError(f"MATCHi public access unavailable, HTTP {response.status_code}")
    response.raise_for_status()
    if len(response.content) > 2_000_000:
        raise MatchiUnavailableError("MATCHi returned an unexpectedly large response")
    return response


def get_draycott_availability(
    day: str, *, start_time: str = "00:00", end_time: str = "23:59", duration: int = 90,
) -> dict[str, Any]:
    """Make one schedule GET and at most one anonymous price GET. No retries."""
    parsed_day, _, _ = _validate(day, start_time, end_time, duration)
    today = datetime.now(LONDON).date()
    if not today <= parsed_day <= today + timedelta(days=MAX_LOOKAHEAD_DAYS):
        raise ValueError(f"Live lookup is limited to today through {MAX_LOOKAHEAD_DAYS} days ahead")
    response = _public_get("/book/schedule", {"facilityId": FACILITY_ID, "date": day, "sport": 5, "lang": "en_US"})
    result = parse_schedule(response.text, day=day, start_time=start_time, end_time=end_time, duration=duration)
    slots = result["data"]["availability"][0]["slots"]
    priced = slots[:MAX_PRICED_SLOTS]
    result["meta"]["price_checked_count"] = len(priced)
    if priced:
        try:
            response = _public_get("/book/getSlotPrices", [("slotId", s["slot_id"]) for s in priced])
            payload = response.json() if response.content.strip() else []
            if not isinstance(payload, list):
                raise ValueError("Unexpected price response")
            by_id = {s["slot_id"]: s for s in priced}
            for entry in payload:
                if (not isinstance(entry, dict) or not isinstance(entry.get("slotId"), str)
                        or entry["slotId"] not in by_id or entry.get("currency") != "GBP"):
                    continue
                try:
                    value = Decimal(str(entry.get("price")))
                except InvalidOperation:
                    continue
                if not value.is_finite() or value < 0:
                    continue
                by_id[entry["slotId"]].update(
                    price=f"{value} GBP", price_status="public_quote",
                    price_source_url=BASE_URL + "/book/getSlotPrices?" + urlencode({"slotId": entry["slotId"]}),
                    price_fetched_at=datetime.now(timezone.utc).isoformat(),
                )
            count = sum(s["price"] is not None for s in slots)
            result["meta"].update(priced_count=count, price_status="public_quote" if count == len(slots) else "partial" if count else "unavailable")
        except (requests.RequestException, MatchiUnavailableError, ValueError, InvalidOperation):
            result["meta"]["price_status"] = "unavailable"
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="Read-only Draycott MATCHi public schedule. Never books.")
    parser.add_argument("date", help="YYYY-MM-DD, today through 14 days ahead")
    parser.add_argument("--start", default="00:00", help="Earliest London start, HH:MM")
    parser.add_argument("--end", default="23:59", help="Latest London finish, HH:MM")
    parser.add_argument("--duration", default=90, type=int, help="Exact minutes, default 90")
    args = parser.parse_args()
    try:
        result = get_draycott_availability(args.date, start_time=args.start, end_time=args.end, duration=args.duration)
    except (ValueError, requests.RequestException, MatchiUnavailableError) as exc:
        print(json.dumps({"ok": False, "error": str(exc), "provider": "matchi"}, indent=2))
        raise SystemExit(1) from exc
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
