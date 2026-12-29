import base64
import json

import httpx
import pytest

from nexus_tools_gramps import api, client


@pytest.fixture
def service(monkeypatch, tmp_path):
    password_file = tmp_path / "fixture"
    password_file.write_text("fictional-password\n")
    for name, value in {
        "NEXUS_ENV_FILE": "/dev/null",
        "GRAMPS_URL": "https://tree.invalid/sub/api/",
        "GRAMPS_USERNAME": "fixture",
        "GRAMPS_PASSWORD_FILE": str(password_file),
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("GRAMPS_CA_FILE", raising=False)
    client._client.cache_clear()
    requests = []
    replies = []

    def send(method, url, **options):
        assert not options.pop("follow_redirects") and not options.pop("trust_env")
        assert options.pop("verify") and options.pop("timeout")
        req = httpx.Request(method, url, **options)
        assert url.startswith("https://tree.invalid/sub/api/")
        if req.url.path.endswith("/token/"):
            assert method == "POST" and json.loads(req.content) == {
                "username": "fixture",
                "password": "fictional-password",
            }
            return httpx.Response(200, json={"access_token": "fictional-token"})
        assert req.headers["Authorization"] == "Bearer fictional-token"
        requests.append(req)
        return replies.pop(0)

    monkeypatch.setattr(httpx, "request", send)
    yield requests, replies
    assert not replies
    client._client.cache_clear()


def transaction(kind="Note", action="add"):
    return httpx.Response(
        201,
        json=[
            {
                "_class": kind,
                "handle": "new1",
                "type": action,
                "new": {
                    "gramps_id": "N0100",
                    "text": {"string": "Should not appear in receipt"},
                },
            }
        ],
    )


def test_read(service):
    requests, replies = service
    replies.extend(
        [
            httpx.Response(
                200, json={"object_counts": {"people": 2}, "researcher": "omit"}
            ),
            httpx.Response(200, json=[], headers={"X-Total-Count": "3"}),
            httpx.Response(200, json=[{"handle": "i1"}]),
        ]
    )
    assert api.get_metadata() == {"object_counts": {"people": 2}}
    assert api.search("Test & Co", kind="source", page=2, limit=1) == {
        "items": [],
        "page": 2,
        "total": 3,
    }
    assert api.list_objects("person", gramps_id="I0001")["items"][0]["handle"] == "i1"
    assert [r.url.path for r in requests] == [
        "/sub/api/metadata/",
        "/sub/api/search/",
        "/sub/api/people/",
    ]
    assert dict(requests[1].url.params) == {
        "query": "Test & Co",
        "type": "source",
        "page": "2",
        "pagesize": "1",
    }
    assert requests[2].url.params["gramps_id"] == "I0001"


@pytest.mark.parametrize(
    "kind,collection",
    [
        ("note", "notes"),
        ("family", "families"),
        ("person", "people"),
        ("event", "events"),
        ("place", "places"),
        ("citation", "citations"),
        ("source", "sources"),
    ],
)
def test_creation(service, kind, collection):
    requests, replies = service
    replies.append(transaction(kind.title()))
    obj = {"private": True}
    result = api.create_object(kind, obj)
    assert result == {
        "changes": [
            {"action": "add", "kind": kind, "handle": "new1", "gramps_id": "N0100"}
        ]
    }
    assert (
        requests[0].method == "POST"
        and requests[0].url.path == f"/sub/api/{collection}/"
    )
    assert json.loads(requests[0].content) == obj


def record():
    return httpx.Response(
        200,
        headers={"etag": '"rev1"'},
        json={
            "handle": "p1",
            "private": True,
            "primary_name": {
                "first_name": "Alex",
                "surname_list": [{"surname": "Example"}],
            },
            "note_list": ["n1"],
            "event_ref_list": [{"ref": "e1"}],
        },
    )


def test_guarded_merge(service):
    requests, replies = service
    replies.extend([record(), transaction("Person", "update")])
    result = api.update_object(
        "person",
        "p1",
        '"rev1"',
        {
            "primary_name": {"first_name": "Alexandra"},
            "note_list": ["n1", "n2"],
            "event_ref_list": [{"ref": "e2"}],
        },
    )
    assert result["changes"][0]["action"] == "update"
    assert [r.method for r in requests] == ["GET", "PUT"]
    assert requests[1].url.path == "/sub/api/people/p1"
    assert requests[1].headers["If-Match"] == '"rev1"'
    obj = json.loads(requests[1].content)
    assert obj["primary_name"] == {
        "first_name": "Alexandra",
        "surname_list": [{"surname": "Example"}],
    }
    assert obj["note_list"] == ["n1", "n2"] and obj["event_ref_list"] == [
        {"ref": "e1"},
        {"ref": "e2"},
    ]


@pytest.mark.parametrize(
    "etag,changes",
    [
        ("old", {"private": True}),
        ('"rev1"', {"private": False}),
        ('"rev1"', {"event_ref_list": [{"ref": "e1"}]}),
        ('"rev1"', {"note_list": None}),
    ],
)
def test_refuse_edit(service, etag, changes):
    requests, replies = service
    replies.append(record())
    with pytest.raises(ValueError):
        api.update_object("person", "p1", etag, changes)
    assert [r.method for r in requests] == ["GET"]


def test_fail_closed(service):
    requests, _ = service
    for attempt in [
        lambda: api.get_object("person", "../users"),
        lambda: api.create_object("media", {"path": "anything"}),
        lambda: api.list_objects("users"),
        lambda: api.list_objects("person", page=0),
        lambda: api.update_object("person", "p1", "old", {"handle": "p2"}),
        lambda: api.upload_media("YmFk", "image/png"),
    ]:
        with pytest.raises(ValueError):
            attempt()
    assert not requests


def test_upload(service):
    requests, replies = service
    replies.append(transaction("Media"))
    body = b"%PDF-fixture"
    assert (
        api.upload_media(base64.b64encode(body).decode(), "application/pdf")["changes"][
            0
        ]["kind"]
        == "media"
    )
    assert requests[0].url.path == "/sub/api/media/" and requests[0].content == body
    assert requests[0].headers["Content-Type"] == "application/pdf"


@pytest.mark.parametrize("status", [302, 403, 412, 429, 500])
def test_no_retry_or_error_echo(service, status):
    requests, replies = service
    replies.append(httpx.Response(status, json={"error": "private contents"}))
    with pytest.raises(RuntimeError) as err:
        api.create_object("source", {"title": "Example"})
    assert len(requests) == 1
    assert "private" not in str(err.value)
