"""Regression checks for bulk file DELETE bodies; all HTTP is mocked."""

import importlib
import json
from unittest.mock import MagicMock
from urllib.parse import parse_qs, urlsplit

import pytest

from nexus import tool_catalog
from nexus.test_helpers import add_tool_pack_paths, configure_tool_packages

add_tool_pack_paths(("nexus_tools_sonarr", "nexus_tools_radarr"))


@pytest.fixture(params=[("sonarr", "episode", "episodeFileIds"), ("radarr", "movie", "movieFileIds")])
def service(request, monkeypatch):
    namespace, resource, ids_key = request.param
    module = importlib.import_module(f"nexus_tools_{namespace}.delete_{resource}file_bulk")
    client_module = importlib.import_module(f"nexus_tools_{namespace}.client")
    client = getattr(client_module, namespace.title() + "Client")(
        base_url=f"https://{namespace}.invalid", api_key="test-only"
    )
    monkeypatch.setattr(module, "get_client", lambda: client)
    response = MagicMock()
    response.__enter__.return_value.read.return_value = b""
    http = MagicMock(return_value=response)
    monkeypatch.setattr(client_module.urllib.request, "urlopen", http)
    return namespace, resource, ids_key, getattr(module, f"delete_{resource}file_bulk"), client, http


@pytest.mark.parametrize("legacy", [False, True])
def test_bulk_delete_sends_exact_file_ids_in_json_body(service, legacy):
    namespace, resource, key, delete, _, http = service
    ids = [91, 4, 37]
    original = {key: ids}
    if legacy:
        result = delete(original)
    else:
        result = delete(body=original)
    assert result is None
    req = http.call_args.args[0]
    assert req.method == "DELETE"
    assert req.full_url == f"https://{namespace}.invalid/api/v3/{resource}file/bulk"
    assert req.get_header("Content-type") == "application/json"
    assert json.loads(req.data) == {key: ids}
    assert original == {key: ids}  # no mutation of approved arguments


@pytest.mark.parametrize("invalid", [None, [], "1,2", [0], [-1], [True], [1, "2"], [1.0]])
def test_bulk_delete_rejects_missing_or_unsafe_ids_before_http(service, invalid):
    _, _, key, delete, _, http = service
    with pytest.raises(ValueError, match="non-empty list of positive integer"):
        delete(body={key: invalid})
    http.assert_not_called()


def test_bulk_delete_rejects_ambiguous_scope_before_http(service):
    _, _, key, delete, _, http = service
    with pytest.raises(ValueError, match="not both"):
        delete(params={key: [1]}, body={key: [2]})
    http.assert_not_called()


@pytest.mark.parametrize("kwargs", [{"body": [1]}, {"params": [1]}, {}])
def test_bulk_delete_rejects_invalid_arguments(service, kwargs):
    *_, delete, client, http = service
    with pytest.raises(ValueError):
        delete(**kwargs)
    http.assert_not_called()


def test_bulk_delete_preserves_separate_query_options(service):
    _, _, key, delete, _, http = service
    delete(params={"customOption": "kept"}, body={key: [8]})
    req = http.call_args.args[0]
    assert parse_qs(urlsplit(req.full_url).query) == {"customOption": ["kept"]}
    assert json.loads(req.data) == {key: [8]}


def test_client_delete_existing_params_remain_query_only(service):
    _, _, _, _, client, http = service
    client.delete("queue/12", {"removeFromClient": "true"}, api_path="/api/v9")
    req = http.call_args.args[0]
    assert urlsplit(req.full_url).path == "/api/v9/queue/12"
    assert parse_qs(urlsplit(req.full_url).query) == {"removeFromClient": ["true"]}
    assert req.data is None


def test_bulk_file_tools_remain_discoverable_with_body_signature(monkeypatch):
    configure_tool_packages(monkeypatch, ("nexus_tools_sonarr", "nexus_tools_radarr"))
    catalog = tool_catalog.get_catalog(refresh=True)
    for namespace, resource in (("sonarr", "episode"), ("radarr", "movie")):
        spec = catalog[f"{namespace}.delete_{resource}file_bulk"]
        assert "params:" in spec.signature
        assert "body:" in spec.signature
        assert "JSON body" in spec.description


def test_sonarr_timeout_setting_reaches_http_and_refreshes_cached_client(monkeypatch):
    from nexus_tools_sonarr import client as client_module

    settings = {"SONARR_URL": "https://sonarr.invalid", "SONARR_API_KEY": "test-only", "SONARR_TIMEOUT_S": "90"}
    monkeypatch.setattr(client_module, "get_setting", settings.get)
    monkeypatch.setattr(client_module, "_default_client", None)
    monkeypatch.setattr(client_module, "_default_client_key", None)
    response = MagicMock()
    response.__enter__.return_value.read.return_value = b""
    http = MagicMock(return_value=response)
    monkeypatch.setattr(client_module.urllib.request, "urlopen", http)

    first = client_module.get_client()
    assert first.timeout_s == 90.0
    assert client_module.get_client() is first
    first.delete("episodefile/bulk", body={"episodeFileIds": [7]})
    assert http.call_args.kwargs["timeout"] == 90.0
    assert json.loads(http.call_args.args[0].data) == {"episodeFileIds": [7]}
    settings["SONARR_TIMEOUT_S"] = "120"
    second = client_module.get_client()
    assert second is not first
    assert second.timeout_s == 120.0


@pytest.mark.parametrize("setting, expected", [(None, 30.0), ("90", 90.0), ("1.5", 1.5)])
def test_sonarr_timeout_default_and_configured_values(monkeypatch, setting, expected):
    from nexus_tools_sonarr import client as client_module

    monkeypatch.setattr(client_module, "get_setting", lambda key: setting)
    assert client_module._get_timeout_s() == expected


@pytest.mark.parametrize("setting", ["invalid", "0", "-1"])
def test_sonarr_timeout_rejects_invalid_configuration(monkeypatch, setting):
    from nexus_tools_sonarr import client as client_module

    monkeypatch.setattr(client_module, "get_setting", lambda key: setting)
    with pytest.raises(ValueError, match="SONARR_TIMEOUT_S"):
        client_module._get_timeout_s()
