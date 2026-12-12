from datetime import datetime, timedelta

from nexus.test_helpers import add_tool_pack_paths

add_tool_pack_paths(("nexus_tools_starling",))

from nexus_tools_starling import curated


def test_settled_category_history_spans_years_without_duplicate_items(monkeypatch):
    windows = []

    class FeedClient:
        def get(self, endpoint, params=None):
            if endpoint == "accounts":
                return {"accounts": [{"accountUid": "account", "defaultCategory": "main"}]}
            assert endpoint == "feed/account/account/settled-transactions-between"
            start = datetime.fromisoformat(params["minTransactionTimestamp"])
            end = datetime.fromisoformat(params["maxTransactionTimestamp"])
            assert end - start <= timedelta(days=365)
            windows.append((start, end))
            return {"feedItems": [
                {"feedItemUid": "boundary", "categoryUid": "space"},
                {"feedItemUid": "unrelated", "categoryUid": "main"},
                {"feedItemUid": f"item-{len(windows)}", "categoryUid": "space"},
            ]}

    monkeypatch.setattr(curated, "get_client", FeedClient)
    result = curated.query_feed_items_by_category_between(
        "2024-01-01", "2025-04-01", account_uid="account", category_uid="space", settled_only=True
    )
    assert len(windows) == 2
    assert windows[0][1] == windows[1][0]
    assert [item["feed_item_uid"] for item in result["feed_items"]] == ["boundary", "item-1", "item-2"]
