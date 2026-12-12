"""Nexus integration contracts for the unchanged public MATCHi provider."""

from __future__ import annotations

from datetime import datetime, timezone
from hashlib import sha256
from html import escape
import inspect
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest
import requests

PACK_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = PACK_ROOT.parents[1]
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(PACK_ROOT))

from nexus_tools_matchi import client, provider  # noqa: E402
from nexus_tools_matchi.get_availability import get_availability  # noqa: E402


DAY = "2026-11-08"
FETCHED_AT = "2026-11-06T20:30:00+00:00"


class FrozenDateTime(datetime):
    @classmethod
    def now(cls, tz=None):
        value = cls(2026, 11, 6, 20, 30, tzinfo=timezone.utc)
        return value.astimezone(tz) if tz is not None else value.replace(tzinfo=None)


@pytest.fixture(autouse=True)
def frozen_clock_and_no_live_requests(monkeypatch):
    monkeypatch.setattr(provider, "datetime", FrozenDateTime)
    monkeypatch.setattr(provider.requests, "get", lambda *args, **kwargs: pytest.fail("Unexpected live provider request"))


def slot(start, end, *, court="Court 1", slot_id="exact"):
    def minutes(value):
        hour, minute = map(int, value.split(":"))
        return hour * 60 + minute

    title = escape(f"Available<br>{court}<br> {start} - {end}", quote=True)
    return (
        f'<td class="slot free" slotid="{slot_id}" data-slot-duration="30" '
        f'data-slot-min-duration="{minutes(end) - minutes(start)}" '
        f'data-slot-can-start="true" title="{title}"></td>'
    )


def schedule(*slots, day=DAY, sport="5"):
    sport_query = f"&amp;sport={sport}" if sport is not None else ""
    return (
        '<ul id="sportTabs"><li class="active">'
        f'<a href="/book/schedule?facilityId=2669&amp;date={day}{sport_query}">Padel</a>'
        '</li></ul><table id="schedule-table"><tr>' + "".join(slots) + '</tr></table>'
    )


def response(content, *, status=200, content_type="text/html"):
    result = requests.Response()
    result.status_code = status
    result._content = content.encode("utf-8")
    result.encoding = "utf-8"
    result.headers["Content-Type"] = content_type
    result.url = provider.BASE_URL + "/book/schedule"
    if 300 <= status < 400:
        result.headers["Location"] = "/login"
    return result


def mock_http(monkeypatch, html, *, prices=None, schedule_error=None, price_error=None, status=200):
    calls = []

    def get(url, **kwargs):
        calls.append((url, kwargs))
        if url == provider.BASE_URL + "/book/schedule":
            if schedule_error:
                raise schedule_error
            return response(html, status=status)
        assert url == provider.BASE_URL + "/book/getSlotPrices"
        if price_error:
            raise price_error
        return response(json.dumps(prices if prices is not None else []), content_type="application/json")

    monkeypatch.setattr(provider.requests, "get", get)
    return calls


def test_catalog_discovers_then_loads_only_the_read_tool_without_network(tmp_path):
    empty_env = tmp_path / "empty.env"
    empty_env.write_text("", encoding="utf-8")
    code = """
import inspect
import sys
from nexus.tool_catalog import get_catalog
catalog = get_catalog(refresh=True)
assert set(catalog) == {'matchi.get_availability'}
spec = catalog['matchi.get_availability']
assert spec.tool_class == 'read'
assert 'Draycott' in spec.description
assert 'nexus_tools_matchi.provider' not in sys.modules
assert 'nexus_tools_matchi.client' not in sys.modules
import requests
def no_network(*args, **kwargs):
    raise AssertionError('Catalog or tool load must not access the provider')
requests.get = no_network
from nexus.tool_registry import ensure_tool_loaded
tool = ensure_tool_loaded('matchi.get_availability')
assert tool.tool_class == 'read'
params = inspect.signature(tool.function).parameters
assert list(params) == ['day', 'start_time', 'end_time', 'duration']
assert params['day'].default is inspect.Parameter.empty
assert params['start_time'].kind is inspect.Parameter.KEYWORD_ONLY
assert params['start_time'].default == '00:00'
assert params['end_time'].default == '23:59'
assert params['duration'].default == 90
print('catalog and load passed')
"""
    env = {
        **os.environ,
        "PYTHONPATH": os.pathsep.join([str(REPO_ROOT), str(PACK_ROOT)]),
        "NEXUS_TOOL_PACKAGES": "nexus_tools_matchi",
        "NEXUS_ENV_FILE": str(empty_env),
    }
    result = subprocess.run(
        [sys.executable, "-c", code], cwd=tmp_path, env=env,
        capture_output=True, text=True, timeout=15, check=True,
    )
    assert result.stdout.strip() == "catalog and load passed"


def test_provider_snapshot_matches_packaged_provenance():
    module_path = Path(provider.__file__)
    provenance = json.loads(module_path.with_name("upstream.json").read_text(encoding="utf-8"))
    assert sha256(module_path.read_bytes()).hexdigest() == provenance["sha256"]
    assert Path(provenance["source"]).name == "matchi.py"
    assert provenance["snapshot_date"] == "2026-11-06"


def test_tool_and_client_pass_exact_arguments_and_result_unchanged(monkeypatch):
    sentinel = {"ok": True, "data": {"availability": []}, "future_optional_field": {"value": None}}
    calls = []

    def lookup(day, **kwargs):
        calls.append((day, kwargs))
        return sentinel

    monkeypatch.setattr(provider, "get_draycott_availability", lookup)
    assert get_availability(DAY, start_time="09:30", end_time="15:30", duration=120) is sentinel
    assert calls == [(DAY, {"start_time": "09:30", "end_time": "15:30", "duration": 120})]
    assert client.get_availability(DAY) is sentinel
    assert calls[-1] == (DAY, {"start_time": "00:00", "end_time": "23:59", "duration": 90})


@pytest.mark.parametrize("error", [
    ValueError("invalid fixture"),
    provider.MatchiUnavailableError("provider fixture unavailable"),
    requests.Timeout("transport fixture timeout"),
])
def test_tool_preserves_explicit_provider_exceptions(monkeypatch, error):
    def fail(*args, **kwargs):
        raise error

    monkeypatch.setattr(provider, "get_draycott_availability", fail)
    with pytest.raises(type(error)) as caught:
        get_availability(DAY)
    assert caught.value is error


@pytest.mark.parametrize("day, kwargs", [
    ("2026-11-05", {}),
    ("2026-11-21", {}),
    ("20261108", {}),
    (DAY, {"duration": True}),
    (DAY, {"duration": 45}),
    (DAY, {"start_time": "9:00"}),
    (DAY, {"start_time": "15:00", "end_time": "09:00"}),
])
def test_invalid_inputs_fail_before_any_provider_request(day, kwargs):
    with pytest.raises(ValueError):
        get_availability(day, **kwargs)


def test_caller_cannot_select_arbitrary_url_or_facility():
    with pytest.raises(TypeError):
        get_availability(DAY, url="https://unrelated.invalid", facility_id="other")


def test_confirmed_and_contiguous_results_preserve_prices_sources_and_freshness(monkeypatch):
    html = schedule(
        slot("09:00", "10:30"),
        slot("09:00", "10:00", court="Court 2", slot_id="candidate-a"),
        slot("09:30", "10:30", court="Court 2", slot_id="candidate-b"),
    )
    calls = mock_http(monkeypatch, html, prices=[{"slotId": "exact", "price": "48.00", "currency": "GBP"}])
    result = get_availability(DAY, start_time="09:00", end_time="10:30")
    direct = provider.get_draycott_availability(DAY, start_time="09:00", end_time="10:30")
    assert result == direct
    assert json.loads(json.dumps(result)) == result
    confirmed = result["data"]["availability"][0]["slots"]
    candidates = result["data"]["contiguous_candidates"][0]["slots"]
    assert len(confirmed) == len(candidates) == 1
    assert confirmed[0]["price"] == "48.00 GBP"
    assert confirmed[0]["booking_duration_confirmed"] is True
    assert confirmed[0]["availability_status"] == "advertised_duration"
    assert candidates[0]["price"] is None
    assert candidates[0]["booking_duration_confirmed"] is False
    assert candidates[0]["availability_status"] == "contiguous_candidate"
    assert candidates[0]["evidence_slot_ids"] == ["candidate-a", "candidate-b"]
    for item in confirmed + candidates:
        assert item["fetched_at"] == FETCHED_AT
        assert item["timezone"] == "Europe/London"
        assert item["starts_at"] == DAY + "T09:00:00+00:00"
        assert item["ends_at"] == DAY + "T10:30:00+00:00"
        assert item["player_count"] is None
        assert item["source_url"].startswith("https://www.matchi.se/book/schedule?")
    assert confirmed[0]["price_fetched_at"] == FETCHED_AT
    assert result["meta"]["advertised_count"] == result["meta"]["candidate_count"] == 1
    assert result["meta"]["price_status"] == "public_quote"
    assert calls[0][1]["params"] == {"facilityId": "2669", "date": DAY, "sport": 5, "lang": "en_US"}
    assert calls[1][1]["params"] == [("slotId", "exact")]
    assert all(kwargs["timeout"] == 20 and kwargs["allow_redirects"] is False for _, kwargs in calls)


def test_valid_empty_schedule_is_success_without_price_request(monkeypatch):
    calls = mock_http(monkeypatch, schedule())
    result = get_availability(DAY)
    assert result["ok"] is True
    assert result["data"]["availability"][0]["slots"] == []
    assert result["data"]["contiguous_candidates"][0]["slots"] == []
    assert result["meta"]["price_checked_count"] == 0
    assert len(calls) == 1


@pytest.mark.parametrize("status", [302, 403, 429, 503])
def test_schedule_http_failures_do_not_become_empty_success(monkeypatch, status):
    calls = mock_http(monkeypatch, schedule(), status=status)
    with pytest.raises((provider.MatchiUnavailableError, requests.RequestException)):
        get_availability(DAY)
    assert len(calls) == 1


def test_unrelated_html_does_not_become_empty_success(monkeypatch):
    calls = mock_http(monkeypatch, "<html><h1>Login required</h1></html>")
    with pytest.raises(provider.MatchiUnavailableError):
        get_availability(DAY)
    assert len(calls) == 1


@pytest.mark.parametrize("sport", ["1", "", None], ids=["wrong", "blank", "missing"])
def test_wrong_or_missing_active_sport_is_not_rescued_by_inactive_padel_link(monkeypatch, sport):
    html = schedule(slot("09:00", "10:30"), sport=sport)
    inactive_padel = (
        '<li><a href="/book/schedule?facilityId=2669&amp;'
        f'date={DAY}&amp;sport=5">Padel</a></li>'
    )
    html = html.replace('</li></ul>', '</li>' + inactive_padel + '</ul>', 1)
    calls = mock_http(monkeypatch, html)
    with pytest.raises(provider.MatchiUnavailableError, match="Draycott padel schedule"):
        get_availability(DAY)
    assert len(calls) == 1


def test_price_transport_failure_retains_availability_and_unknown_price(monkeypatch):
    calls = mock_http(monkeypatch, schedule(slot("09:00", "10:30")), price_error=requests.Timeout("price timeout"))
    result = get_availability(DAY)
    assert result["ok"] is True
    assert result["data"]["availability"][0]["slots"][0]["price"] is None
    assert result["meta"]["price_status"] == "unavailable"
    assert "priced_count" not in result["meta"]
    assert len(calls) == 2


def test_public_price_lookup_is_bounded_and_unquoted_slots_remain_unknown(monkeypatch):
    html = schedule(*(slot("09:00", "10:30", court=f"Court {i:02d}", slot_id=f"slot-{i}") for i in range(25)))
    calls = mock_http(monkeypatch, html, prices=[{"slotId": f"slot-{i}", "price": "48", "currency": "GBP"} for i in range(25)])
    result = get_availability(DAY)
    assert len(calls) == 2
    assert len(calls[1][1]["params"]) == 24
    assert result["meta"]["advertised_count"] == 25
    assert result["meta"]["price_checked_count"] == result["meta"]["priced_count"] == 24
    assert result["meta"]["price_status"] == "partial"
    assert sum(item["price"] is None for item in result["data"]["availability"][0]["slots"]) == 1
