"""Exercise the allow-list with synthetic records only."""

import json
from copy import deepcopy

import pytest

from nexus_tools_karakeep import api


def row(i=1):
    return {
        "id": f"bookmark-{i}",
        "createdAt": "2026-12-12T15:00:00.000Z",
        "archived": False,
        "title": "  Test   title   ",
        "tags": [{"id": "private", "name": "testing", "owner": "private"}],
        "owner": "private",
        "note": "private",
        "assets": ["private"],
        "content": {
            "type": "link",
            "url": "https://example.org/info?x=1",
            "title": "Page title",
            "htmlContent": "private" * 13000,
            "text": "private",
        },
    }


@pytest.mark.parametrize(
    "op,args,path",
    [
        (api.list_bookmarks, (), "bookmarks"),
        (api.search_bookmarks, ("test phrase",), "bookmarks/search"),
    ],
)
def test_contract_and_compatibility(monkeypatch, op, args, path):
    body = {"bookmarks": [row()], "nextCursor": "next+/=", "owner": "private"}
    snapshot = deepcopy(body)
    calls = []

    def request(path, params):
        calls.append((path, params))
        return body

    monkeypatch.setattr(api, "request", request)
    assert op(*args, 100, "first") == body
    assert op(*args, 100, "first", compact=False) == body
    result = op(*args, 100, "first", compact=True)
    assert body == snapshot
    assert result == {
        "bookmarks": [
            {
                "id": "bookmark-1",
                "createdAt": body["bookmarks"][0]["createdAt"],
                "archived": False,
                "title": "Test title",
                "tags": [{"name": "testing"}],
                "content": {
                    "type": "link",
                    "url": "https://example.org/info?x=1",
                    "title": "Page title",
                },
            }
        ],
        "nextCursor": "next+/=",
    }
    assert "private" not in json.dumps(result)
    params = {"cursor": "first", **({"q": args[0]} if args else {})}
    assert calls == [(path, dict(params, limit=limit)) for limit in (100, 100, 16)]


def test_walk_without_gaps(monkeypatch):
    def request(path, params):
        offset = int(params.get("cursor", "0"))
        end = min(offset + params["limit"], 173)
        return {
            "bookmarks": [row(i) for i in range(offset, end)],
            "nextCursor": str(end) if end < 173 else None,
        }

    monkeypatch.setattr(api, "request", request)
    cursor = None
    seen = []
    while True:
        p = api.list_bookmarks(100, cursor, compact=True)
        seen.extend(x["id"] for x in p["bookmarks"])
        cursor = p["nextCursor"]
        if not cursor:
            break
    assert seen == [f"bookmark-{i}" for i in range(173)]


@pytest.mark.parametrize(
    "content",
    [
        {"type": "text", "text": "private"},
        {"type": "asset", "url": "https://example.org/private"},
        {"type": "link", "url": "javascript:private"},
        {"type": "link", "url": "https://private@example.org/"},
        {"type": "link", "url": "https://example.org/\x00private"},
        {"type": "link", "url": "https://example.org/" + "private" * 1100},
        {"type": "link", "url": "https://example.org:65536"},
        {"type": "link", "url": None},
        {"type": "link", "url": "https://[private"},
        {"type": "link", "url": {"type": "private"}},
        None,
    ],
)
def test_discard_non_links(content):
    data = row()
    data["content"] = content
    assert "content" not in api._compact_row(data)


@pytest.mark.parametrize("value", [1, 0, "true", "false", {}, None])
def test_boolean_only(monkeypatch, value):
    monkeypatch.setattr(api, "request", lambda *a, **k: pytest.fail("network request"))
    with pytest.raises(ValueError):
        api.list_bookmarks(compact=value)


@pytest.mark.parametrize(
    "page",
    [
        {},
        {"bookmarks": {}},
        {"bookmarks": [{}]},
        {"bookmarks": [None]},
        {"bookmarks": [row()], "nextCursor": False},
        {"bookmarks": [row()], "nextCursor": "x" * 2100},
        {"bookmarks": [row()] * 17},
    ],
)
def test_malformed_page(monkeypatch, page):
    monkeypatch.setattr(api, "request", lambda *a, **k: page)
    with pytest.raises(RuntimeError):
        api.list_bookmarks(compact=True)


@pytest.mark.parametrize("ch", ['"', "\n", "\x01", "🫖", "雪"])
def test_escaped_result_budget(monkeypatch, ch):
    data = row()
    data.update(title=ch * 4000, id="a" * 128, tags=[{"name": ch * 4000}] * 500)
    data["content"].update(title=ch * 4000, url="https://example.org/" + ch * 2000)
    monkeypatch.setattr(
        api,
        "request",
        lambda *a, **k: {"bookmarks": [data] * 16, "nextCursor": "x" * 2046},
    )
    page = api.list_bookmarks(compact=True)
    assert len(page["bookmarks"]) == 16
    assert len(json.dumps(page, ensure_ascii=False)) < 64000
