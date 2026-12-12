import json
from urllib.error import URLError

import pytest

from nexus.test_helpers import add_tool_pack_paths

add_tool_pack_paths(("nexus_tools_starling",))

from nexus_tools_starling import settle_up_client as client
from nexus_tools_starling.build_settle_up_link import build_settle_up_link
from nexus_tools_starling.errors import StarlingValidationError

BASE = "https://settleup.starlingbank.com/alex-example-123abc"


@pytest.fixture
def configured(tmp_path, monkeypatch):
    path = tmp_path / "settle-up.json"
    path.write_text(json.dumps({"base_url": BASE, "recipient_name": "Alex Example"}))
    monkeypatch.setattr(client, "get_setting", lambda key: str(path))
    return path


class Response:
    status = 200

    def __init__(self, url, recipient="Alex Example", payment_link=True):
        self.url = url
        self.body = f'<span class="landing-page__intro--purple">{recipient}</span>'
        if payment_link:
            self.body += '<a href="/alex-example-123abc/pay?amount=35.93">Pay</a>'

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def geturl(self):
        return self.url

    def read(self, limit):
        return self.body.encode()[:limit]


def test_success_checks_fresh_page_each_time(configured, monkeypatch):
    calls = []

    def open_page(url, timeout):
        calls.append((url, timeout))
        return Response(url)

    monkeypatch.setattr(client.urllib.request, "urlopen", open_page)
    first = build_settle_up_link(3593)
    second = build_settle_up_link(3593)
    assert first["url"] == BASE + "?amount=35.93"
    assert first["recipient"] == "Alex Example"
    assert first["amount_minor_units"] == 3593
    assert first["checked_at"]
    assert second["url"] == first["url"]
    assert calls == [(first["url"], 5), (first["url"], 5)]


@pytest.mark.parametrize("amount", [0, -1, 99, True, 3593.0, "3593"])
def test_invalid_amount_never_opens_page(configured, monkeypatch, amount):
    def unexpected(*args, **kwargs):
        pytest.fail("Invalid amount made a network request")

    monkeypatch.setattr(client.urllib.request, "urlopen", unexpected)
    with pytest.raises(StarlingValidationError):
        build_settle_up_link(amount)


@pytest.mark.parametrize("recipient,payment_link", [("Someone Else", True), ("Alex Example", False), ("", False)])
def test_unverified_page_never_returns_link(configured, monkeypatch, recipient, payment_link):
    monkeypatch.setattr(client.urllib.request, "urlopen", lambda url, timeout: Response(url, recipient, payment_link))
    with pytest.raises(StarlingValidationError, match="could not be verified"):
        build_settle_up_link(3593)


def test_network_failure_never_returns_link(configured, monkeypatch):
    def unavailable(*args, **kwargs):
        raise URLError("unavailable")

    monkeypatch.setattr(client.urllib.request, "urlopen", unavailable)
    with pytest.raises(URLError):
        build_settle_up_link(3593)


@pytest.mark.parametrize("status,redirect", [(404, False), (200, True)])
def test_error_or_redirect_never_returns_link(configured, monkeypatch, status, redirect):
    def open_page(url, timeout):
        response = Response(url + "/unexpected" if redirect else url)
        response.status = status
        return response

    monkeypatch.setattr(client.urllib.request, "urlopen", open_page)
    with pytest.raises(StarlingValidationError, match="redirected or did not return"):
        build_settle_up_link(3593)


@pytest.mark.parametrize("base", ["https://example.com/alex", "http://settleup.starlingbank.com/alex", BASE + "?amount=1.00", BASE + "#fragment"])
def test_invalid_config_rejected_before_network(configured, monkeypatch, base):
    configured.write_text(json.dumps({"base_url": base, "recipient_name": "Alex Example"}))
    monkeypatch.setattr(client.urllib.request, "urlopen", lambda *args, **kwargs: pytest.fail("Invalid config made a network request"))
    with pytest.raises(StarlingValidationError):
        build_settle_up_link(3593)
