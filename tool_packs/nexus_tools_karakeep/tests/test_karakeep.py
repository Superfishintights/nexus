import json

import httpx
import pytest

from nexus_tools_karakeep import api


@pytest.fixture
def service(monkeypatch):
    monkeypatch.setenv("NEXUS_ENV_FILE", "/dev/null")
    monkeypatch.setenv("KARAKEEP_BASE_URL", "https://bookmarks.invalid/root/")
    monkeypatch.setenv("KARAKEEP_API_KEY", "synthetic-key")
    monkeypatch.delenv("KARAKEEP_API_KEY_FILE", raising=False)
    requests = []

    def send(method, url, **kwargs):
        assert kwargs["follow_redirects"] is False
        assert kwargs["trust_env"] is False
        assert url.startswith("https://bookmarks.invalid/root/api/v1/")
        req = httpx.Request(
            method,
            url,
            headers=kwargs["headers"],
            params=kwargs["params"],
            json=kwargs["json"],
        )
        requests.append(req)
        return httpx.Response(200, json={"id": "abc"})

    monkeypatch.setattr(httpx, "request", send)
    return requests


@pytest.mark.parametrize("status", [200, 201])
def test_save(service, monkeypatch, status):
    send = httpx.request

    def respond(*args, **kwargs):
        result = send(*args, **kwargs)
        result.status_code = status
        return result

    monkeypatch.setattr(httpx, "request", respond)
    url = "https://example.org/a?x=1&y=2"
    assert api.save_link(url, note="Read later") == {
        "id": "abc",
        "created": status == 201,
    }
    (req,) = service
    assert (req.method, req.url.path) == ("POST", "/root/api/v1/bookmarks")
    assert req.headers["Authorization"] == "Bearer synthetic-key"
    assert json.loads(req.content) == {"type": "link", "url": url, "note": "Read later"}


def test_tag_by_name(service):
    api.add_tags("abc_123", [" reading ", "reading", "science"])
    (req,) = service
    assert (req.method, req.url.path) == ("POST", "/root/api/v1/bookmarks/abc_123/tags")
    assert json.loads(req.content) == {
        "tags": [{"tagName": "reading"}, {"tagName": "science"}]
    }


def test_reads(service, monkeypatch, tmp_path):
    key = tmp_path / "key"
    key.write_text("synthetic-file-key\n")
    monkeypatch.setenv("KARAKEEP_API_KEY_FILE", str(key))
    monkeypatch.setenv("KARAKEEP_BASE_URL", "https://bookmarks.invalid/root/api/v1/")
    api.list_bookmarks()
    api.search_bookmarks("C++ & Rust", 3, "a+/=")
    api.get_bookmark("abc", True)
    api.list_tags(4, "next")
    assert all(
        r.method == "GET" and r.headers["Authorization"] == "Bearer synthetic-file-key"
        for r in service
    )
    assert [(r.url.path, dict(r.url.params)) for r in service] == [
        ("/root/api/v1/bookmarks", {"limit": "20"}),
        (
            "/root/api/v1/bookmarks/search",
            {"limit": "3", "cursor": "a+/=", "q": "C++ & Rust"},
        ),
        ("/root/api/v1/bookmarks/abc", {"includeContent": "true"}),
        ("/root/api/v1/tags", {"limit": "4", "cursor": "next"}),
    ]


@pytest.mark.parametrize(
    "fn,args",
    [
        (api.save_link, ["file:///tmp/example"]),
        (api.save_link, ["https://test@example.org"]),
        (api.get_bookmark, ["../tags"]),
        (api.get_bookmark, [".."]),
        (api.search_bookmarks, [" "]),
        (api.list_tags, [False]),
        (api.list_bookmarks, [101]),
        (api.add_tags, ["abc", "bad"]),
        (api.add_tags, ["abc", [""]]),
        (api.add_tags, ["abc", []]),
    ],
)
def test_invalid_input(service, fn, args):
    with pytest.raises(ValueError):
        fn(*args)
    assert not service


@pytest.mark.parametrize("status", [200, 302, 401, 500, None])
def test_no_secrets_or_retries(service, monkeypatch, status):
    def fail(*args, **kwargs):
        service.append(1)
        if status is None:
            raise httpx.ReadTimeout("synthetic-key")
        return httpx.Response(status, json={"error": "synthetic-key"})

    monkeypatch.setattr(httpx, "request", fail)
    with pytest.raises(RuntimeError, match="before retrying") as exc:
        api.save_link("https://example.org")
    assert "synthetic-key" not in str(exc.value)
    assert service == [1]


def test_no_credentials(service, monkeypatch):
    monkeypatch.delenv("KARAKEEP_API_KEY")
    with pytest.raises(ValueError, match="KARAKEEP_API_KEY"):
        api.list_tags()
    assert not service
