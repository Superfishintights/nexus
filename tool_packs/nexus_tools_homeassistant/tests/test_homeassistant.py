"""Read-only request contracts and privacy boundaries using synthetic records."""

from __future__ import annotations

from datetime import datetime, timezone
import http.client
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import urllib.error
import urllib.request

import pytest

PACK = Path(__file__).resolve().parents[1]
REPO = PACK.parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(PACK))

from nexus_tools_homeassistant import api, client  # noqa: E402


NOW = "2026-11-06T21:15:00+00:00"
UPDATED = "2026-11-05T10:00:00+00:00"
TOKEN = "synthetic-private-token"


class FrozenDateTime(datetime):
    @classmethod
    def now(cls, tz=None):
        value = cls(2026, 11, 6, 21, 15, tzinfo=timezone.utc)
        return value.astimezone(tz) if tz else value.replace(tzinfo=None)


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.setattr(client, "datetime", FrozenDateTime)
    monkeypatch.setattr(client.urllib.request, "build_opener", lambda *args: pytest.fail("Unexpected network request"))
    monkeypatch.setattr(client.urllib.request, "urlopen", lambda *args, **kwargs: pytest.fail("Unexpected network request"))
    monkeypatch.setattr(client, "get_setting", lambda name: os.environ.get(name))
    monkeypatch.delenv("HOMEASSISTANT_URL", raising=False)
    monkeypatch.delenv("HOMEASSISTANT_TOKEN_FILE", raising=False)


def entity(entity_id="sensor.temperature", state="21.5", **attributes):
    return {
        "entity_id": entity_id, "state": state,
        "attributes": attributes or {"device_class": "temperature", "unit_of_measurement": "°C"},
        "last_changed": UPDATED, "last_updated": UPDATED,
        "context": {"user_id": "private-user", "id": "private-context"},
    }


@pytest.fixture
def configured(monkeypatch, tmp_path):
    path = tmp_path / "ha-token"
    path.write_text(TOKEN + "\n")
    path.chmod(0o600)
    monkeypatch.setenv("HOMEASSISTANT_URL", "http://ha.invalid:8123")
    monkeypatch.setenv("HOMEASSISTANT_TOKEN_FILE", str(path))
    return path


class Response:
    status = 200

    def __init__(self, value):
        self.raw = value if isinstance(value, bytes) else json.dumps(value).encode()
        self.read_sizes = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def read(self, size):
        self.read_sizes.append(size)
        return self.raw[:size]


@pytest.fixture
def wire(monkeypatch, configured):
    state = {"calls": [], "handlers": [], "responses": {}, "reads": []}

    class Opener:
        def open(self, request, *, timeout):
            assert timeout == 10
            state["calls"].append(request)
            path = urllib.parse.urlsplit(request.full_url).path
            result = state["responses"][path]
            if isinstance(result, Exception):
                raise result
            response = Response(result)
            state["reads"].append(response)
            return response

    def build(*handlers):
        state["handlers"].extend(handlers)
        return Opener()

    monkeypatch.setattr(client.urllib.request, "build_opener", build)
    return state


def test_unconfigured_health_is_disabled_and_entity_reads_refuse():
    assert api.get_health() == {"status": "disabled", "reason": "homeassistant_not_configured", "observed_at": NOW}
    with pytest.raises(client.HomeAssistantNotConfigured):
        api.list_entities()
    with pytest.raises(client.HomeAssistantNotConfigured):
        api.get_entity("sensor.temperature")


@pytest.mark.parametrize("missing", ["HOMEASSISTANT_URL", "HOMEASSISTANT_TOKEN_FILE"])
def test_partial_configuration_is_disabled(configured, monkeypatch, missing):
    monkeypatch.delenv(missing)
    assert api.get_health()["status"] == "disabled"


def test_health_emits_only_whitelisted_fields_and_header_stays_private(wire):
    wire["responses"] = {
        "/api/": {"message": "API running.", "token": TOKEN},
        "/api/config": {"version": "2026.11.0", "state": "RUNNING", "latitude": 52.123456,
                        "longitude": -1.987654, "location_name": "Private home", "external_url": "https://private.invalid/?token=hidden"},
    }
    result = api.get_health()
    assert result == {"status": "ok", "version": "2026.11.0", "core_state": "RUNNING", "observed_at": NOW}
    assert TOKEN not in json.dumps(result)
    assert [request.get_method() for request in wire["calls"]] == ["GET", "GET"]
    assert all(request.get_header("Authorization") == "Bearer " + TOKEN for request in wire["calls"])
    assert all(TOKEN not in request.full_url and request.data is None for request in wire["calls"])
    assert any(isinstance(handler, client._NoRedirects) for handler in wire["handlers"])
    assert all(handler.proxies == {} for handler in wire["handlers"] if isinstance(handler, urllib.request.ProxyHandler))


def test_entity_reports_observation_separately_from_old_device_timestamp(wire):
    wire["responses"]["/api/states/sensor.temperature"] = entity()
    result = api.get_entity("sensor.temperature")
    assert result == {
        "entity_id": "sensor.temperature", "domain": "sensor", "state": "21.5", "state_redacted": False,
        "attributes": {"device_class": "temperature", "unit_of_measurement": "°C"},
        "last_changed": UPDATED, "last_updated": UPDATED, "observed_at": NOW,
    }
    assert "context" not in result


def test_paged_entities_sort_filter_and_keep_accurate_counts(wire):
    wire["responses"]["/api/states"] = [entity("sensor.c"), entity("light.a", "on"), entity("sensor.a"), entity("sensor.b")]
    first = api.list_entities(domain="sensor", limit=2)
    second = api.list_entities(domain="sensor", limit=2, offset=first["next_offset"])
    assert [row["entity_id"] for row in first["entities"] + second["entities"]] == ["sensor.a", "sensor.b", "sensor.c"]
    assert first["total_matches"] == second["total_matches"] == 3
    assert first["next_offset"] == 2 and second["next_offset"] is None
    assert api.list_entities(domain="missing")["total_matches"] == 0
    assert api.list_entities(offset=100)["entities"] == []
    assert all(row["observed_at"] == NOW for row in first["entities"])


@pytest.mark.parametrize("arguments", [
    {"limit": 0}, {"limit": 101}, {"limit": True}, {"limit": 1.5},
    {"offset": -1}, {"offset": False}, {"offset": "0"},
    {"domain": "Sensor"}, {"domain": "sensor/../config"}, {"domain": ""},
])
def test_invalid_page_arguments_fail_before_config_or_network(arguments):
    with pytest.raises(ValueError):
        api.list_entities(**arguments)


@pytest.mark.parametrize("value", ["sensor.x/../config", "sensor.x?token=secret", "sensor.x#fragment", "Sensor.foo", "sensor", "", None])
def test_invalid_entity_ids_fail_before_config_or_network(value):
    with pytest.raises(ValueError):
        api.get_entity(value)


@pytest.mark.parametrize("record", [
    entity("sensor.home_latitude", "52.123456"),
    entity("sensor.home_lon", "-1.987654"),
    entity("sensor.position", "52.123456", friendly_name="Home latitude"),
    entity("sensor.position", "52.123456", device_class="longitude"),
    entity("sensor.position", "52.123456", unit_of_measurement="degrees"),
    entity("sensor.position", "52.123456", unit_of_measurement="degrees "),
    entity("sensor.position", "52.123456", unit_of_measurement="°N"),
    entity("sensor.position", "52.123456", unit_of_measurement="°E"),
    entity("sensor.position", "52.123456", latitude=52.123456),
    entity("zone.home", "1", latitude=52.123456, longitude=-1.987654),
    entity("device_tracker.mobile", "52.123456"),
    entity("person.owner", "52.123456"),
    entity("sensor.api_token", TOKEN),
    entity("sensor.door_pin", "123456"),
    entity("input_text.note", "123456"),
    entity("camera.front", "idle", access_token=TOKEN, entity_picture="/api/camera_proxy/camera.front?token=hidden"),
])
def test_sensitive_entities_withhold_state_and_all_attributes(record):
    summary = client.summarize_entity(record, NOW)
    assert summary["state"] is None and summary["state_redacted"] is True
    assert summary["attributes"] == {}
    assert "52.123456" not in json.dumps(summary)
    assert TOKEN not in json.dumps(summary)


@pytest.mark.parametrize("state", [
    "https://ha.invalid/path?token=hidden", "/api/camera_proxy/front?token=hidden",
    "eyJhbGciOiJIUzI1NiJ9.private.signature", "52.123456,-1.987654",
    "private free-form content", "NaN", "1e9999", {"access_token": TOKEN},
])
def test_unknown_text_urls_and_nonfinite_states_are_withheld(state):
    result = client.summarize_entity(entity(state=state), NOW)
    assert result["state"] is None and result["state_redacted"] is True


def test_nonwhitelisted_attributes_are_never_copied_even_nested():
    result = client.summarize_entity(entity(
        friendly_name="Fixture temperature", device_class="temperature", unit_of_measurement="°C",
        entity_picture="https://private.invalid/?token=hidden", extra={"secret": TOKEN},
        address="Private address", latitude_nested={"latitude": 52.123456},
    ), NOW)
    assert TOKEN not in json.dumps(result) and "Private address" not in json.dumps(result)
    assert set(result["attributes"]) <= {"device_class", "unit_of_measurement", "state_class"}


def test_untrusted_units_class_and_timestamps_are_not_returned():
    record = entity(device_class=TOKEN, unit_of_measurement="https://private.invalid", state_class={"token": TOKEN})
    record.update(last_updated="https://private.invalid/?token=hidden", last_changed="2026-11-06T10:00:00")
    result = client.summarize_entity(record, NOW)
    assert result["attributes"] == {}
    assert result["last_updated"] is result["last_changed"] is None


@pytest.mark.parametrize("path", ["/api/services/light/turn_on", "/api/template", "/api/stream", "https://evil.invalid/", "/api/states/sensor.x?token=secret"])
def test_client_rejects_every_unlisted_endpoint(configured, path):
    with pytest.raises(ValueError):
        client.get_client()._get(path)


@pytest.mark.parametrize("code", [301, 302, 303, 307, 308])
def test_redirect_handler_refuses_without_building_second_request(code):
    request = urllib.request.Request("http://ha.invalid/api/", headers={"Authorization": "Bearer " + TOKEN})
    with pytest.raises(client.HomeAssistantError, match="redirect refused"):
        client._NoRedirects().redirect_request(request, None, code, "", {}, "https://elsewhere.invalid/")


@pytest.mark.parametrize("url", ["https://user:secret@ha.invalid", "http://ha.invalid/?token=secret", "http://ha.invalid/#secret", "http://ha.invalid/api", "file:///tmp/ha", "http://ha.invalid:70000", "http://ha.invalid\n"])
def test_url_configuration_cannot_embed_credentials_or_escape_origin(url):
    with pytest.raises(client.HomeAssistantError):
        client.HomeAssistantClient(url, TOKEN)


@pytest.mark.parametrize("kind", ["public", "symlink", "missing", "oversize", "newline", "fifo"])
def test_token_file_must_be_private_regular_and_bounded(configured, monkeypatch, kind):
    if kind == "public":
        configured.chmod(0o644)
    elif kind == "symlink":
        link = configured.with_name("link")
        link.symlink_to(configured)
        monkeypatch.setenv("HOMEASSISTANT_TOKEN_FILE", str(link))
    elif kind == "missing":
        configured.unlink()
    elif kind == "oversize":
        configured.write_bytes(b"x" * 8193)
    elif kind == "fifo":
        configured.unlink()
        os.mkfifo(configured, 0o600)
    else:
        configured.write_text("first\nsecond")
    with pytest.raises(client.HomeAssistantError) as caught:
        client.get_client()
    assert TOKEN not in str(caught.value) and str(configured) not in str(caught.value)


def test_token_rotation_is_read_on_next_call(configured):
    first = client.get_client()
    configured.write_text("replacement-fixture-token")
    second = client.get_client()
    assert first._token == TOKEN and second._token == "replacement-fixture-token"


@pytest.mark.parametrize("error", [
    urllib.error.HTTPError("http://ha.invalid/?token=hidden", 401, TOKEN, {}, io.BytesIO(TOKEN.encode())),
    urllib.error.URLError(TOKEN), TimeoutError(TOKEN), http.client.BadStatusLine(TOKEN),
])
def test_provider_failures_never_return_raw_secret_bodies_or_error_details(wire, error):
    wire["responses"]["/api/states/sensor.temperature"] = error
    with pytest.raises(client.HomeAssistantError) as caught:
        api.get_entity("sensor.temperature")
    assert TOKEN not in str(caught.value) and "hidden" not in str(caught.value)


@pytest.mark.parametrize("raw", [b"x" * (client.MAX_RESPONSE_BYTES + 1), b"not json", b"\xff"])
def test_response_reads_are_bounded_and_invalid_json_fails_closed(wire, raw):
    wire["responses"]["/api/states"] = raw
    with pytest.raises(client.HomeAssistantError):
        api.list_entities()
    assert wire["reads"][0].read_sizes == [client.MAX_RESPONSE_BYTES + 1]


def test_wrong_entity_and_duplicate_lists_fail_closed(wire):
    wire["responses"]["/api/states/sensor.temperature"] = entity("sensor.other")
    with pytest.raises(client.HomeAssistantError, match="different entity"):
        api.get_entity("sensor.temperature")
    wire["responses"]["/api/states"] = [entity(), entity()]
    with pytest.raises(client.HomeAssistantError, match="duplicate"):
        api.list_entities()


def test_catalog_discovers_three_read_tools_and_imports_without_config_or_network(tmp_path):
    env_file = tmp_path / "empty.env"
    env_file.write_text("")
    code = '''
import inspect
import sys
import urllib.request
urllib.request.urlopen = lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError('network'))
urllib.request.build_opener = urllib.request.urlopen
from nexus.tool_catalog import get_catalog
catalog = get_catalog(refresh=True)
assert set(catalog) == {'homeassistant.get_health', 'homeassistant.list_entities', 'homeassistant.get_entity'}
assert all(spec.tool_class == 'read' and spec.alias_of is None for spec in catalog.values())
assert 'nexus_tools_homeassistant.client' not in sys.modules
from nexus.tool_registry import ensure_tool_loaded
tools = {name: ensure_tool_loaded(name) for name in catalog}
assert str(inspect.signature(tools['homeassistant.get_entity'].function)) == '(entity_id: str) -> dict'
assert list(inspect.signature(tools['homeassistant.list_entities'].function).parameters) == ['domain', 'limit', 'offset']
assert tools['homeassistant.get_health'].function()['status'] == 'disabled'
'''
    env = {**os.environ, "NEXUS_TOOL_PACKAGES": "nexus_tools_homeassistant", "NEXUS_ENV_FILE": str(env_file),
           "PYTHONPATH": os.pathsep.join([str(REPO), str(PACK)]), "PYTHONDONTWRITEBYTECODE": "1"}
    env.pop("HOMEASSISTANT_URL", None)
    env.pop("HOMEASSISTANT_TOKEN_FILE", None)
    subprocess.run([sys.executable, "-c", code], check=True, env=env, cwd=tmp_path, capture_output=True, text=True)
