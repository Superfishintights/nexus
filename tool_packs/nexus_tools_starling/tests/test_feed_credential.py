"""Check default feed access with synthetic clients only."""

import pytest

from nexus.test_helpers import add_tool_pack_paths

add_tool_pack_paths(("nexus_tools_starling",))

from nexus_tools_starling import curated  # noqa: E402


def test_feed_only_credential(monkeypatch):
    paths = []

    class Feed:
        def __init__(self, *, token):
            assert token == "fixture"

        def get(self, path, params=None):
            paths.append(path)
            if path == "accounts":
                return {"accounts": [{"accountUid": "a", "defaultCategory": "c"}]}
            return {"feedItems": []}

    def missing():
        raise curated.StarlingAuthError("unconfigured")

    monkeypatch.setattr(curated, "get_client", missing)
    monkeypatch.setattr(curated, "StarlingClient", Feed)
    monkeypatch.setattr(
        curated,
        "get_setting",
        lambda *names: "fixture" if names == ("STARLING_TOKEN_READ_EDIT",) else None,
    )
    query = curated.query_feed_items_by_category_between
    dates = ("2026-12-01", "2026-12-02")
    assert query(*dates)["count"] == 0
    assert query(*dates, settled_only=True)["count"] == 0
    for key in ("account_uid", "category_uid"):
        with pytest.raises(curated.StarlingAuthError):
            query(*dates, **{key: "other"})
    with pytest.raises(curated.StarlingAuthError):
        curated.get_account_snapshot()
    monkeypatch.setattr(
        Feed, "get", lambda self, path: {"accounts": [{"accountUid": "a"}]}
    )
    with pytest.raises(curated.StarlingValidationError):
        query(*dates, settled_only=True)
    monkeypatch.setattr(curated, "get_setting", lambda *names: None)
    with pytest.raises(curated.StarlingAuthError):
        query(*dates)
    assert paths == [
        "accounts",
        "feed/account/a/category/c/paginated-transactions",
        "accounts",
        "feed/account/a/settled-transactions-between",
    ]


def test_existing_token_blocks_fallback(monkeypatch):
    def unavailable():
        raise curated.StarlingAuthError("existing configuration failed")

    monkeypatch.setattr(curated, "get_client", unavailable)
    monkeypatch.setattr(curated, "get_setting", lambda *names: "fixture")
    monkeypatch.setattr(
        curated, "StarlingClient", lambda **kw: pytest.fail("unexpected token change")
    )
    with pytest.raises(
        curated.StarlingAuthError, match="existing configuration failed"
    ):
        curated.query_feed_items_by_category_between("2025-01-01", "2025-01-02")


@pytest.mark.parametrize("primary", [True, False])
def test_settled_feed_uses_configured_account_and_default_category(
    monkeypatch, primary
):
    calls = []

    class Feed:
        def get(self, path, params=None):
            calls.append(path)
            if path == "accounts":
                return {
                    "accounts": [
                        {"accountUid": "first", "defaultCategory": "a"},
                        {"accountUid": "configured", "defaultCategory": "b"},
                    ]
                }
            return {
                "feedItems": [
                    {"feedItemUid": "other", "categoryUid": "a"},
                    {"feedItemUid": "match", "categoryUid": "b"},
                ]
            }

    def get_client():
        if primary:
            return Feed()
        raise curated.StarlingAuthError("no primary token")

    def fallback(*, token):
        assert not primary and token == "fixture"
        return Feed()

    settings = {
        "STARLING_ACCOUNT_UID": "configured",
        "STARLING_TOKEN_READ_EDIT": "fixture",
    }
    monkeypatch.setattr(curated, "get_client", get_client)
    monkeypatch.setattr(curated, "StarlingClient", fallback)
    monkeypatch.setattr(curated, "get_setting", lambda *names: settings.get(names[0]))
    result = curated.query_feed_items_by_category_between(
        "2025-01-01", "2025-01-02", settled_only=True
    )
    assert calls == ["accounts", "feed/account/configured/settled-transactions-between"]
    assert result["account_uid"] == "configured" and result["category_uid"] == "b"
    assert [row["feed_item_uid"] for row in result["feed_items"]] == ["match"]
