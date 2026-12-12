"""Notification configuration checks without sending network requests."""

from unittest.mock import Mock

import pytest

from nexus.test_helpers import add_tool_pack_paths

add_tool_pack_paths(("nexus_tools_playtomic",))

from nexus_tools_playtomic import api, client


def test_unconfigured_topic_rejects_without_sending(monkeypatch):
    monkeypatch.delenv("PLAYTOMIC_NTFY_TOPIC", raising=False)
    send = Mock()
    monkeypatch.setattr(client.requests, "post", send)

    with pytest.raises(ValueError, match="PLAYTOMIC_NTFY_TOPIC is required"):
        client.notify("Available court")

    send.assert_not_called()


def test_configured_topic_receives_message_and_title(monkeypatch):
    monkeypatch.setenv("PLAYTOMIC_NTFY_TOPIC", " https://notify.example.invalid/padel ")
    response = Mock(status_code=200, ok=True, text="accepted")
    send = Mock(return_value=response)
    monkeypatch.setattr(client.requests, "post", send)

    result = client.notify("Court costs £24", title="Court availability")

    send.assert_called_once_with(
        "https://notify.example.invalid/padel",
        data="Court costs £24".encode(),
        headers={"Title": "Court availability"},
        timeout=15,
    )
    assert result == {"status_code": 200, "ok": True, "text": "accepted"}


def test_unavailable_open_matches_do_not_send(monkeypatch):
    send = Mock()
    monkeypatch.setattr(api, "notify", send)
    with pytest.raises(ValueError, match="Open-match notifications are unavailable"):
        api.find_open_matches(send_ntfy=True)
    send.assert_not_called()


def test_legacy_and_explicit_notification_paths_match(monkeypatch):
    get_slots = Mock(return_value=[])
    send = Mock(return_value={"ok": True})
    monkeypatch.setattr(api, "get_availability", get_slots)
    monkeypatch.setattr(api, "notify", send)
    read = api.get_court_availability("2026-12-12", tenant_ids=["club"])
    send.assert_not_called()
    written = api.send_court_availability("2026-12-12", tenant_ids=["club"])
    assert written == {**read, "notification": {"ok": True}}
    assert get_slots.call_args_list[0] == get_slots.call_args_list[1]
    send.assert_called_once_with(read["summary"], title="Padel availability")
    send.reset_mock()
    legacy = api.get_court_availability("2026-12-12", tenant_ids=["club"], send_ntfy=True)
    assert legacy == written
    send.assert_called_once_with(read["summary"], title="Padel availability")


def test_both_notification_paths_are_write_operations(monkeypatch):
    from nexus.tool_catalog import get_catalog
    monkeypatch.setenv("NEXUS_TOOL_PACKAGES", "nexus_tools_playtomic")
    catalog = get_catalog(refresh=True)
    for name in ("playtomic.get_court_availability", "playtomic.send_court_availability"):
        assert catalog[name].tool_class == "write"


@pytest.mark.parametrize("status,expected", [(403, client.bot.CapabilityUnavailableError), (404, client.requests.HTTPError)])
def test_provider_refusal_is_distinct_from_no_slots(monkeypatch, status, expected):
    response = client.requests.Response()
    response.status_code = status
    request = Mock(side_effect=client.requests.HTTPError(response=response))
    monkeypatch.setattr(client.bot, "get_availability", request)
    with pytest.raises(expected):
        client.get_availability("2026-12-12")


def test_shortener_only_accepts_configured_https_origin(monkeypatch, tmp_path):
    key_file = tmp_path / "api-key"
    key_file.write_text("fixture-key")
    env_file = tmp_path / "env"
    env_file.write_text(
        f"PADDY_LINKS_API_KEY_FILE={key_file}\n"
        "PADDY_LINKS_API_URL=https://internal.example.invalid\n"
        "PADDY_LINKS_PUBLIC_HOST=links.example.invalid\n"
        "PLAYTOMIC_NTFY_TOPIC=https://notify.example.invalid/padel\n"
    )
    for name in ("PADDY_LINKS_API_KEY_FILE", "PADDY_LINKS_API_URL",
                 "PADDY_LINKS_PUBLIC_HOST", "PLAYTOMIC_NTFY_TOPIC"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NEXUS_ENV_FILE", str(env_file))
    direct = "https://example.invalid/club"
    allowed = "https://links.example.invalid/b/abc1234567"
    response = Mock(status_code=200, ok=True, text="accepted")
    post = Mock(return_value=response)
    monkeypatch.setattr(client.requests, "post", post)
    for link, expected in ((allowed, allowed),
                          (allowed.replace(".invalid/", ".invalid.evil/"), direct),
                          (allowed.replace("https:", "http:"), direct)):
        response.json.return_value = {"links": {direct: link}}
        slot = {"booking_url": direct}
        client.bot._shorten_booking_urls([{"slots": [slot]}])
        assert slot == {"booking_url": expected, "direct_booking_url": direct}
    client.notify("Available court")
    assert post.call_args.args == ("https://notify.example.invalid/padel",)
