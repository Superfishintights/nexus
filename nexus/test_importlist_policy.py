"""Radarr list discovery must not require a mutation approval."""

import importlib
from unittest.mock import MagicMock

import pytest

from nexus import tool_catalog
from nexus.test_helpers import configure_tool_packages
from nexus.tool_policy import ToolPolicy, classify_tool_name
from nexus.tool_registry import ensure_tool_loaded


READ_CASES = (
    ("get_importlist", "importlist", {}),
    ("get_importlist_by_id", "importlist/12", {"id": 12}),
    ("get_importlist_movie", "importlist/movie", {}),
    ("get_importlist_schema", "importlist/schema", {}),
)


@pytest.fixture
def radarr_catalog(monkeypatch):
    configure_tool_packages(monkeypatch, ("nexus_tools_radarr",))
    return tool_catalog.get_catalog(refresh=True)


@pytest.mark.parametrize("operation, endpoint, kwargs", READ_CASES)
def test_list_reads_are_available_to_read_only_policy(radarr_catalog, operation, endpoint, kwargs):
    del endpoint, kwargs
    name = f"radarr.{operation}"
    policy = ToolPolicy(mode="restricted", allowed_classes=frozenset({"read"}))

    assert classify_tool_name(name) == "read"
    spec = tool_catalog.resolve_tool_request(name, catalog=radarr_catalog, policy=policy, allow_aliases=False)
    assert spec.tool_class == "read"
    assert ensure_tool_loaded(name).tool_class == "read"


@pytest.mark.parametrize(
    "name, expected",
    [
        ("radarr.create_importlist", "admin"),
        ("radarr.update_importlist_by_id", "admin"),
        ("radarr.update_importlist_bulk", "admin"),
        ("radarr.create_importlist_movie", "admin"),
        ("radarr.create_importlist_test", "admin"),
        ("radarr.create_importlist_action_by_name", "admin"),
        ("radarr.get_config_importlist", "admin"),
        ("radarr.get_config_importlist_by_id", "admin"),
        ("radarr.update_config_importlist_by_id", "admin"),
        ("radarr.delete_importlist_by_id", "destructive"),
        ("radarr.delete_importlist_bulk", "destructive"),
        ("radarr.create_system_restart", "admin"),
        ("radarr.get_system_backup", "admin"),
        ("other.get_importlist", "admin"),
        ("radarr.get_importlist_unknown", "admin"),
        ("n8n.import_workflow", "admin"),
        ("radarr.create_movie", "write"),
        ("radarr.get_movie", "read"),
    ],
)
def test_list_read_exception_does_not_broaden_other_operations(name, expected):
    assert classify_tool_name(name) == expected


def test_list_settings_and_mutations_remain_hidden_from_read_only_policy(radarr_catalog):
    policy = ToolPolicy(mode="restricted", allowed_classes=frozenset({"read"}))
    for name in (
        "radarr.create_importlist",
        "radarr.get_config_importlist",
        "radarr.get_config_importlist_by_id",
        "radarr.delete_importlist_by_id",
    ):
        with pytest.raises(KeyError):
            tool_catalog.resolve_tool_request(name, catalog=radarr_catalog, policy=policy, allow_aliases=False)


@pytest.mark.parametrize("operation, endpoint, kwargs", READ_CASES)
def test_list_read_wrappers_send_only_get_requests(radarr_catalog, monkeypatch, operation, endpoint, kwargs):
    del radarr_catalog
    module = importlib.import_module(f"nexus_tools_radarr.{operation}")
    client_module = importlib.import_module("nexus_tools_radarr.client")
    client = client_module.RadarrClient(base_url="https://radarr.invalid", api_key="test-only")
    monkeypatch.setattr(module, "get_client", lambda: client)
    response = MagicMock()
    response.__enter__.return_value.read.return_value = b"[]"
    response.__enter__.return_value.headers.get.return_value = "application/json"
    response.__enter__.return_value.headers.get_content_charset.return_value = "utf-8"
    http = MagicMock(return_value=response)
    monkeypatch.setattr(client_module.urllib.request, "urlopen", http)

    assert getattr(module, operation)(**kwargs) == []
    request = http.call_args.args[0]
    assert request.method == "GET"
    assert request.full_url == f"https://radarr.invalid/api/v3/{endpoint}"
    assert request.data is None
