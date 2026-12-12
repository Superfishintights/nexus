"""Complete, read-only snapshots of public IMDb title lists for Radarr planning."""

from __future__ import annotations

from datetime import datetime, timezone
import re
from typing import Any, Dict
from urllib.parse import urlsplit

from nexus.tool_registry import register_tool

from .client import get_imdb_client

_PAGE_SIZE = 100
_LIST_ID = re.compile(r"ls[0-9]{1,20}\Z")
_TITLE_ID = re.compile(r"tt[0-9]{1,20}\Z")


def _list_id(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("Provide an IMDb ls list ID or an https://www.imdb.com/list/ls.../ URL.")
    value = value.strip()
    if _LIST_ID.fullmatch(value):
        return value
    parsed = urlsplit(value)
    if (
        parsed.scheme != "https"
        or parsed.netloc.lower() not in {"imdb.com", "www.imdb.com", "m.imdb.com"}
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise ValueError("Only public HTTPS imdb.com list URLs or ls list IDs are supported.")
    match = re.fullmatch(r"/list/(ls[0-9]{1,20})/?", parsed.path)
    if not match:
        raise ValueError("Use an IMDb title list URL /list/ls.../; watchlists and search URLs are not supported.")
    return match.group(1)


def _incomplete(reason: str) -> ValueError:
    return ValueError(f"IMDb list is incomplete: {reason}. No importable snapshot was returned; retry the list read.")


@register_tool(
    namespace="radarr",
    description="Read every entry of a public IMDb ls list URL, with ordered IMDb IDs, titles, years and title types. Returns only a verified complete snapshot; makes no Radarr changes or searches. Use this to plan an IMDb list import when Radarr's native IMDb provider cannot fetch the URL.",
    examples=[
        'load_tool("radarr.get_imdb_list")("https://www.imdb.com/list/ls001818278/")',
        'load_tool("radarr.get_imdb_list")("ls001818278", max_items=1000)',
    ],
    aliases=[],
)
def get_imdb_list(list_id_or_url: str, max_items: int = 1000) -> Dict[str, Any]:
    """Fetch a complete public title-list snapshot without browser state or keys.

    max_items is a safety cap (1..5000), never a truncation limit. Larger lists,
    private/missing lists, challenges, changed counts, and broken pagination raise
    an error instead of returning a partial import. All title types are retained;
    the caller must resolve movie identities and explicitly exclude TV/non-movie
    entries before proposing Radarr changes. This tool does not add or monitor
    movies, create an import list, start searches, or arrange recurring sync.
    """
    list_id = _list_id(list_id_or_url)
    if type(max_items) is not int or not 1 <= max_items <= 5000:
        raise ValueError("max_items must be an integer from 1 to 5000; it caps the complete list, not a partial import.")
    client = get_imdb_client()
    items: list[dict[str, Any]] = []
    seen_items: set[str] = set()
    seen_cursors: set[str] = set()
    after = None
    expected_total = None
    metadata = None
    # A changed upstream page-size contract must not create an unbounded loop.
    for _ in range((max_items + _PAGE_SIZE - 1) // _PAGE_SIZE):
        result = client.get_list_page(list_id, first=min(_PAGE_SIZE, max_items), after=after)
        errors = result.get("errors")
        if errors:
            codes = {str((error.get("extensions") or {}).get("code", "UNKNOWN"))
                     for error in errors if isinstance(error, dict)}
            if "FORBIDDEN" in codes:
                raise ValueError("IMDb list is private or access is forbidden. Ask for a public title list URL.")
            if "RESOURCE_NOT_FOUND" in codes:
                raise ValueError("IMDb list does not exist or is not publicly available.")
            raise _incomplete("IMDb reported a GraphQL error (" + ", ".join(sorted(codes)) + ")")
        data = result.get("data")
        listing = data.get("list") if isinstance(data, dict) else None
        if not isinstance(listing, dict):
            raise ValueError("IMDb list is missing, private, or unavailable; no complete snapshot was returned.")
        try:
            if listing["id"] != list_id or listing["visibility"]["id"] != "PUBLIC":
                raise ValueError("IMDb did not return the requested public list.")
            if listing["listType"]["id"] != "TITLES":
                raise ValueError("IMDb list must contain titles, not people, images, or other list types.")
            title = listing["name"]["originalText"]
            last_modified = listing["lastModifiedDate"]
            search = listing["titleListItemSearch"]
            total = search["total"]
            listed_total = listing["items"]["total"]
            edges = search["edges"]
            page_info = search["pageInfo"]
            has_next = page_info["hasNextPage"]
            cursor = page_info["endCursor"]
        except (KeyError, TypeError) as exc:
            raise _incomplete("required list fields are missing") from exc
        if not isinstance(title, str) or not title or type(total) is not int or total < 0:
            raise _incomplete("the list title or total is invalid")
        if type(listed_total) is not int or listed_total != total:
            raise _incomplete("the list and title-search totals disagree")
        if total > max_items:
            raise ValueError(f"IMDb list contains {total} entries, exceeding max_items={max_items}. Increase the cap up to 5000 or provide a smaller list; nothing was truncated.")
        if expected_total is None:
            expected_total = total
            metadata = (title, last_modified)
        elif total != expected_total or metadata != (title, last_modified):
            raise _incomplete("the list changed during pagination")
        if not isinstance(edges, list) or type(has_next) is not bool:
            raise _incomplete("the page entries or pagination fields are invalid")
        for edge in edges:
            try:
                node = edge["node"]
                entry = edge["title"]
                item_id = node["itemId"]
                position = node["absolutePosition"]
                imdb_id = entry["id"]
                entry_title = entry["titleText"]["text"]
                title_type = entry["titleType"]["id"]
                year = (entry.get("releaseYear") or {}).get("year")
            except (KeyError, TypeError, AttributeError) as exc:
                raise _incomplete("a list entry is missing its identity or metadata") from exc
            if not isinstance(item_id, str) or not item_id or item_id in seen_items:
                raise _incomplete("a list item repeats or is missing its identity")
            if type(position) is not int or position != len(items) + 1:
                raise _incomplete("list positions are missing, repeated, or out of order")
            if not isinstance(imdb_id, str) or not _TITLE_ID.fullmatch(imdb_id):
                raise _incomplete("a title has no valid IMDb ID")
            if not isinstance(entry_title, str) or not entry_title or not isinstance(title_type, str) or not title_type:
                raise _incomplete("a title or title type is missing")
            if year is not None and (type(year) is not int or not 1800 <= year <= 3000):
                raise _incomplete("a release year is invalid")
            items.append({"position": position, "imdb_id": imdb_id, "title": entry_title,
                          "year": year, "title_type": title_type})
            seen_items.add(item_id)
        if len(items) > total:
            raise _incomplete("more entries were returned than the advertised total")
        if not has_next:
            if len(items) != total:
                raise _incomplete(f"received {len(items)} of {total} entries")
            return {
                "list_id": list_id,
                "url": f"https://www.imdb.com/list/{list_id}/",
                "title": title,
                "total_count": total,
                "complete": True,
                "items": items,
                "source": "imdb_public_graphql",
                "fetched_at": datetime.now(timezone.utc).isoformat(),
                "last_modified": last_modified,
            }
        if not edges or len(items) == total or not isinstance(cursor, str) or not cursor or cursor in seen_cursors:
            raise _incomplete("pagination stalled or contradicted the list total")
        seen_cursors.add(cursor)
        after = cursor
    raise _incomplete("pagination exceeded its bounded request budget")
