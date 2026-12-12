from email.message import Message
from io import BytesIO
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from nexus_tools_tautulli.client import TautulliClient


@pytest.mark.parametrize(("cmd", "media_type", "body", "expected"), [
    ("docs_md", "text/html", b"<pre>API</pre>", "<pre>API</pre>"),
    ("download_database", "application/octet-stream", b"\xff\x00",
     {"encoding": "base64", "size_bytes": 2, "content_type": "application/octet-stream", "data": "/wA="}),
    ("pms_image_proxy", "image/png", b"\xff",
     {"encoding": "base64", "size_bytes": 1, "content_type": "image/png", "data": "/w=="}),
    ("pms_image_proxy", "application/json", b'{"response":{"result":"success","data":"abc"}}', "abc"),
])
def test_response_format(monkeypatch, cmd, media_type, body, expected):
    response = BytesIO(body)
    response.headers = Message()
    response.headers["Content-Type"] = media_type
    monkeypatch.setattr("urllib.request.urlopen", lambda *_args, **_kwargs: response)
    assert TautulliClient("http://example.test", "example").call(cmd) == expected


def test_download_error_preserves_message(monkeypatch):
    response = BytesIO(b'{"result":"error","message":"Plex log folder not set"}')
    response.headers = Message()
    response.headers["Content-Type"] = "application/json"
    monkeypatch.setattr("urllib.request.urlopen", lambda *_args, **_kwargs: response)
    with pytest.raises(ValueError, match="Plex log folder not set"):
        TautulliClient("http://example.test", "example").call("download_plex_log")


@pytest.mark.parametrize("reserved", ["cmd", "apikey"])
def test_reserved_parameters_fail_before_request(reserved):
    with pytest.raises(ValueError, match="reserved"):
        TautulliClient("http://example.test", "example").get("status", params={reserved: "other"})
