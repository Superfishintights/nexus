"""Offline wire checks for the three independently installable *arr clients."""

import base64
from email import policy
from email.message import Message
from email.parser import BytesParser
from importlib import import_module
import json
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest


PACKS = Path(__file__).resolve().parents[2]
SERVICES = ("sonarr", "radarr", "prowlarr")
BULK_ROUTES = {
    "sonarr": ["blocklist/bulk", "customformat/bulk", "downloadclient/bulk", "importlist/bulk",
               "importlistexclusion/bulk", "indexer/bulk", "queue/bulk", "series/editor"],
    "radarr": ["blocklist/bulk", "customformat/bulk", "downloadclient/bulk", "importlist/bulk",
               "exclusions/bulk", "indexer/bulk", "queue/bulk", "movie/editor"],
    "prowlarr": ["applications/bulk", "downloadclient/bulk", "indexer/bulk"],
}


@pytest.fixture
def transport(monkeypatch):
    calls = []
    from io import BytesIO

    def open_request(request, timeout):
        calls.append(request)
        response = BytesIO(b'{"ok": true}')
        response.headers = Message()
        response.headers["Content-Type"] = "application/json"
        return response

    monkeypatch.setattr("urllib.request.urlopen", open_request)
    for service in SERVICES:
        monkeypatch.syspath_prepend(str(PACKS / ("nexus_tools_" + service)))
    monkeypatch.syspath_prepend(str(PACKS.parent))

    def get_tool(service, name):
        package = "nexus_tools_" + service
        module = import_module(package + "." + name)
        client_type = getattr(import_module(package + ".client"), service.title() + "Client")
        client = client_type("https://arr.test", "fixture-key")
        monkeypatch.setattr(module, "get_client", lambda: client)
        return getattr(module, name)

    return get_tool, calls


@pytest.mark.parametrize("service,route", [(s, p) for s, paths in BULK_ROUTES.items() for p in paths])
def test_delete_keeps_selection_in_json(service, route, transport):
    get_tool, calls = transport
    key = {"movie/editor": "movieIds", "series/editor": "seriesIds"}.get(route, "ids")
    payload = {key: [17, 29]}
    get_tool(service, "delete_" + route.replace("/", "_"))({"removeFromClient": False}, body=payload)
    request, = calls
    assert request.get_method() == "DELETE"
    version = 1 if service == "prowlarr" else 3
    assert urlsplit(request.full_url).path == f"/api/v{version}/{route}"
    assert parse_qs(urlsplit(request.full_url).query) == {"removeFromClient": ["false"]}
    assert json.loads(request.data) == payload


@pytest.mark.parametrize("service", SERVICES)
def test_backup_sends_one_archive_as_multipart(service, transport):
    get_tool, calls = transport
    archive = b"PK\x03\x04\xffbackup"
    tool = get_tool(service, "create_system_backup_restore_upload")
    assert tool(body={"backup_base64": base64.b64encode(archive).decode()}) == {"ok": True}
    request, = calls
    assert request.get_method() == "POST"
    assert request.full_url.endswith("/system/backup/restore/upload")
    assert request.get_header("X-api-key") == "fixture-key"
    header = request.get_header("Content-type")
    msg = BytesParser(policy=policy.default).parsebytes(f"Content-Type: {header}\r\n\r\n".encode() + request.data)
    part, = msg.iter_parts()
    assert part.get_filename() == "backup.zip"
    assert part.get_payload(decode=True) == archive
    with pytest.raises(ValueError):
        tool(body={})
    assert len(calls) == 1


@pytest.mark.parametrize("service", SERVICES)
def test_binary_response_and_encoded_path(service, transport, monkeypatch):
    get_tool, _ = transport
    from io import BytesIO

    raw = b"\x89PNG\r\n\x1a\n"
    calls = []

    def open_request(request, timeout):
        calls.append(request)
        response = BytesIO(raw)
        response.headers = Message()
        response.headers["Content-Type"] = "image/png"
        return response

    monkeypatch.setattr("urllib.request.urlopen", open_request)
    if service == "prowlarr":
        result = get_tool(service, "get_content_by_path")("art/poster #1.png")
        assert calls[0].full_url.endswith("/content/art/poster%20%231.png")
    else:
        kind = "series" if service == "sonarr" else "movie"
        result = get_tool(service, f"get_mediacover_by_{kind}_id_by_filename")(17, "poster #1.png")
        assert calls[0].full_url.endswith("/mediacover/17/poster%20%231.png")
    assert result == {"encoding": "base64", "data": base64.b64encode(raw).decode(),
                      "content_type": "image/png", "size_bytes": len(raw)}


def test_prowlarr_login_uses_form_body(transport):
    get_tool, calls = transport
    body = {"username": "fixture user", "password": "test&value"}
    get_tool("prowlarr", "create_login")(body=body)
    request, = calls
    assert request.full_url == "https://arr.test/login"
    assert request.get_header("Content-type") == "application/x-www-form-urlencoded"
    assert parse_qs(request.data.decode()) == {k: [v] for k, v in body.items()}
