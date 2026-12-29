"""Keep mock web adapters away from any local configuration or usage stores."""

import os

import pytest

from nexus.test_helpers import add_tool_pack_paths

add_tool_pack_paths(("nexus_tools_web",))

from nexus_tools_web import _hosted, config, meter  # noqa: E402


@pytest.fixture(autouse=True)
def isolated_settings(monkeypatch, tmp_path):
    monkeypatch.setenv("NEXUS_ENV_FILE", os.devnull)
    monkeypatch.setenv("NEXUS_FIRECRAWL_SOCKET", str(tmp_path / "absent.sock"))
    monkeypatch.delenv("NEXUS_WEB_PRIVATE_TERMS", raising=False)
    monkeypatch.delenv("NEXUS_WEB_SOURCE", raising=False)
    monkeypatch.setattr(config, "_DIRECTORY", tmp_path / "secrets")
    monkeypatch.setattr(meter, "ROOT", tmp_path)
    monkeypatch.setattr(_hosted, "_LOCATION", tmp_path)
