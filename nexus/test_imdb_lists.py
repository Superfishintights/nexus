"""IMDb acquisition must return complete source identities, never partial imports."""

from io import BytesIO
import importlib
import json
from unittest.mock import MagicMock
from urllib.error import HTTPError, URLError

import pytest

from nexus import tool_catalog
from nexus.test_helpers import add_tool_pack_paths, configure_tool_packages
from nexus.tool_policy import ToolPolicy, classify_tool_name
from nexus.tool_registry import ensure_tool_loaded

add_tool_pack_paths(("nexus_tools_radarr",))
from nexus_tools_radarr import client as client_module
from nexus_tools_radarr import imdb_lists


def page(start=1, count=2, total=2, *, after=None, has_next=False):
    return {"data": {"list": {
        "id": "ls123", "name": {"originalText": "Example"},
        "visibility": {"id": "PUBLIC"}, "listType": {"id": "TITLES"},
        "lastModifiedDate": "2026-09-01T00:00:00Z", "items": {"total": total},
        "titleListItemSearch": {
            "total": total, "pageInfo": {"endCursor": after, "hasNextPage": has_next},
            "edges": [{"node": {"itemId": f"li{i}", "absolutePosition": i},
                       "title": {"id": f"tt{i:07}", "titleText": {"text": f"Film {i}"},
                                 "releaseYear": {"year": 2000 + i}, "titleType": {"id": "movie"}}}
                      for i in range(start, start + count)],
        },
    }}}


@pytest.fixture
def reader(monkeypatch):
    client = MagicMock()
    monkeypatch.setattr(imdb_lists, "get_imdb_client", lambda: client)
    monkeypatch.setattr(imdb_lists, "_PAGE_SIZE", 2)
    return client


@pytest.mark.parametrize("source", ["ls123", "https://www.imdb.com/list/ls123/", "https://imdb.com/list/ls123?ref_=share"])
def test_complete_ordered_snapshot_and_cursor_pagination(reader, source):
    reader.get_list_page.side_effect = [page(total=3, after="next", has_next=True), page(start=3, count=1, total=3)]
    result = imdb_lists.get_imdb_list(source)
    assert result["complete"] is True
    assert result["total_count"] == 3
    assert result["url"] == "https://www.imdb.com/list/ls123/"
    assert [i["imdb_id"] for i in result["items"]] == ["tt0000001", "tt0000002", "tt0000003"]
    assert [c.kwargs["after"] for c in reader.get_list_page.call_args_list] == [None, "next"]


def test_mixed_types_and_unknown_year_are_preserved_for_explicit_planning(reader):
    response = page()
    entry = response["data"]["list"]["titleListItemSearch"]["edges"][1]["title"]
    entry["titleType"]["id"] = "tvSeries"
    entry["releaseYear"] = None
    reader.get_list_page.return_value = response
    result = imdb_lists.get_imdb_list("ls123")
    assert len(result["items"]) == 2
    assert result["items"][1]["title_type"] == "tvSeries"
    assert result["items"][1]["year"] is None


def test_empty_public_list_is_complete(reader):
    reader.get_list_page.return_value = page(count=0, total=0)
    result = imdb_lists.get_imdb_list("ls123")
    assert result["items"] == [] and result["total_count"] == 0 and result["complete"]


@pytest.mark.parametrize("source", [None, "", "ls1bad", "http://imdb.com/list/ls123/", "https://imdb.com.evil.test/list/ls123/", "https://user:secret@imdb.com/list/ls123/", "https://imdb.com:443/list/ls123/", "https://localhost/list/ls123/", "https://imdb.com/user/ur123/watchlist", "https://imdb.com/list/ls123/export"])
def test_invalid_sources_never_make_network_requests(reader, source):
    with pytest.raises(ValueError):
        imdb_lists.get_imdb_list(source)
    reader.get_list_page.assert_not_called()


@pytest.mark.parametrize("cap", [0, -1, True, 1.5, "100", 5001])
def test_invalid_caps_never_make_network_requests(reader, cap):
    with pytest.raises(ValueError, match="max_items"):
        imdb_lists.get_imdb_list("ls123", max_items=cap)
    reader.get_list_page.assert_not_called()


def test_cap_fails_instead_of_truncating(reader):
    reader.get_list_page.return_value = page(total=3, has_next=True, after="next")
    with pytest.raises(ValueError, match="exceeding max_items=2"):
        imdb_lists.get_imdb_list("ls123", max_items=2)
    assert reader.get_list_page.call_count == 1


@pytest.mark.parametrize("code,message", [("FORBIDDEN", "private"), ("RESOURCE_NOT_FOUND", "does not exist"), ("BAD_USER_INPUT", "GraphQL error")])
def test_upstream_errors_never_return_even_valid_partial_data(reader, code, message):
    response = page()
    response["errors"] = [{"message": "upstream error", "extensions": {"code": code}}]
    reader.get_list_page.return_value = response
    with pytest.raises(ValueError, match=message):
        imdb_lists.get_imdb_list("ls123")


@pytest.mark.parametrize("change,message", [
    (lambda p: p["items"].update(total=9), "totals disagree"),
    (lambda p: p["titleListItemSearch"].update(total=3), "totals disagree"),
    (lambda p: p.update(visibility={"id": "PRIVATE"}), "public list"),
    (lambda p: p.update(listType={"id": "NAMES"}), "must contain titles"),
    (lambda p: p.update(id="ls456"), "requested public list"),
    (lambda p: p["titleListItemSearch"]["edges"][1]["node"].update(itemId="li1"), "repeats"),
    (lambda p: p["titleListItemSearch"]["edges"][1]["node"].update(absolutePosition=1), "positions"),
    (lambda p: p["titleListItemSearch"]["edges"][1]["title"].update(id="bad"), "valid IMDb ID"),
    (lambda p: p["titleListItemSearch"]["edges"].pop(), "received 1 of 2"),
    (lambda p: p["titleListItemSearch"].pop("pageInfo"), "required list fields"),
    (lambda p: p["titleListItemSearch"].update(pageInfo={"hasNextPage": True, "endCursor": "next"}), "contradicted"),
])
def test_malformed_and_incomplete_lists_fail_closed(reader, change, message):
    response = page()
    change(response["data"]["list"])
    reader.get_list_page.return_value = response
    with pytest.raises(ValueError, match=message):
        imdb_lists.get_imdb_list("ls123")


def test_changed_list_between_pages_fails(reader):
    first = page(total=3, after="next", has_next=True)
    second = page(start=3, count=1, total=3)
    second["data"]["list"]["lastModifiedDate"] = "2026-09-02T00:00:00Z"
    reader.get_list_page.side_effect = [first, second]
    with pytest.raises(ValueError, match="changed during pagination"):
        imdb_lists.get_imdb_list("ls123")


def test_repeating_cursor_fails(reader):
    reader.get_list_page.side_effect = [page(total=6, after="same", has_next=True), page(start=3, total=6, after="same", has_next=True)]
    with pytest.raises(ValueError, match="pagination stalled"):
        imdb_lists.get_imdb_list("ls123")
    assert reader.get_list_page.call_count == 2


def test_http_client_is_fixed_host_without_radarr_credentials(monkeypatch):
    monkeypatch.setenv("RADARR_API_KEY", "do-not-leak")
    monkeypatch.setenv("RADARR_URL", "https://private-radarr.invalid")
    response = MagicMock()
    response.__enter__.return_value.status = 200
    response.__enter__.return_value.read.return_value = json.dumps(page()).encode()
    http = MagicMock(return_value=response)
    monkeypatch.setattr(client_module.urllib.request, "urlopen", http)
    assert client_module.get_imdb_client().get_list_page("ls123", first=100, after=None) == page()
    req = http.call_args.args[0]
    assert req.full_url == "https://api.graphql.imdb.com/"
    assert req.method == "POST"
    assert req.get_header("X-api-key") is None
    assert req.get_header("Authorization") is None
    assert req.get_header("Cookie") is None
    assert "do-not-leak" not in str(req.headers)
    body = json.loads(req.data)
    assert body["operationName"] == "NexusPublicList"
    assert "mutation" not in body["query"]
    assert body["variables"] == {"id": "ls123", "first": 100, "after": None}


@pytest.mark.parametrize("status,raw,message", [(202, b"", "HTTP 202"), (200, b"<html>challenge</html>", "non-JSON"), (200, b"[]", "invalid response"), (200, b" " * 2_000_001, "size limit")])
def test_http_challenge_and_bad_payloads_are_clear_errors(monkeypatch, status, raw, message):
    response = MagicMock()
    response.__enter__.return_value.status = status
    response.__enter__.return_value.read.return_value = raw
    monkeypatch.setattr(client_module.urllib.request, "urlopen", MagicMock(return_value=response))
    with pytest.raises(ValueError, match=message):
        client_module.get_imdb_client().get_list_page("ls123", first=100, after=None)


@pytest.mark.parametrize("error,message", [(HTTPError("https://api.graphql.imdb.com/", 403, "Forbidden", {}, BytesIO(b"private")), "HTTP 403"), (URLError("connection lost"), "timed out")])
def test_http_errors_are_clear_without_exposing_response_body(monkeypatch, error, message):
    monkeypatch.setattr(client_module.urllib.request, "urlopen", MagicMock(side_effect=error))
    with pytest.raises(ValueError, match=message):
        client_module.get_imdb_client().get_list_page("ls123", first=100, after=None)


def test_tool_catalog_exposes_read_only_imdb_reader(monkeypatch):
    configure_tool_packages(monkeypatch, ("nexus_tools_radarr",))
    catalog = tool_catalog.get_catalog(refresh=True)
    policy = ToolPolicy(mode="restricted", allowed_classes=frozenset({"read"}))
    name = "radarr.get_imdb_list"
    spec = tool_catalog.resolve_tool_request(name, catalog=catalog, policy=policy, allow_aliases=False)
    assert classify_tool_name(name) == "read"
    assert spec.tool_class == "read"
    assert "max_items" in spec.signature
    # configure_tool_packages clears the registry, while this test module has
    # already imported the reader to exercise it above.
    importlib.reload(imdb_lists)
    assert ensure_tool_loaded(name).tool_class == "read"
