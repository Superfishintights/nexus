"""Small, literal registrations for the Karakeep bookmark workflow."""

from __future__ import annotations

import json
import re
from typing import Any

from nexus.tool_registry import register_tool

from .client import request, web_url


def _page(limit: int, cursor: str | None) -> dict:
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("limit must be an integer between 1 and 100")
    return {"limit": limit, **({"cursor": cursor} if cursor else {})}


# A whole direct result must fit the 64,000-character gateway limit before
# reaching the caller. Page upstream with the real size so no cursor skips rows.
_COMPACT_PAGE = 16


def _label(value: object, size: int) -> str | None:
    if not isinstance(value, str):
        return None
    return " ".join(value.split())[:size]


def _compact_row(row: dict[str, Any]) -> dict[str, Any]:
    bookmark_id = row.get("id")
    if not isinstance(bookmark_id, str) or not re.fullmatch(
        r"[a-zA-Z0-9_-]{1,128}", bookmark_id
    ):
        raise RuntimeError("Invalid Karakeep bookmark ID")
    tags = row.get("tags")
    result = {
        "id": bookmark_id,
        "archived": row.get("archived") if type(row.get("archived")) is bool else None,
        "createdAt": _label(row.get("createdAt"), 48),
        "title": _label(row.get("title"), 160),
        "tags": [
            {"name": name}
            for tag in (tags[:6] if isinstance(tags, list) else ())
            if isinstance(tag, dict) and (name := _label(tag.get("name"), 44))
        ],
    }
    content = row.get("content")
    if isinstance(content, dict) and content.get("type") == "link":
        url = content.get("url")
        if (
            isinstance(url, str)
            and len(url) <= 2048
            and not re.search(r"[\x00-\x1f\x7f]", url)
        ):
            try:
                web_url(url)
            except ValueError:
                pass
            else:
                # Never return a cut-off URL, a credential-bearing URL or arbitrary content fields.
                result["content"] = {
                    "type": "link",
                    "url": url,
                    "title": _label(content.get("title"), 160),
                }
    # Even adversarial Unicode or repeated escape characters must not strand
    # pagination. Keep the original ID for a separate detail lookup.
    for field in ("tags", "title", "content"):
        if len(json.dumps(result, ensure_ascii=False)) <= 3700:
            break
        result[field] = [] if field == "tags" else None
    return result


def _bookmarks(path: str, params: dict, compact: bool) -> dict[str, Any]:
    if type(compact) is not bool:
        raise ValueError("compact must be a boolean")
    if not compact:
        return request(path, params=params)
    params["limit"] = min(_COMPACT_PAGE, params["limit"])
    page = request(path, params=params)
    rows = page.get("bookmarks")
    cursor = page.get("nextCursor")
    if (
        not isinstance(rows, list)
        or len(rows) > params["limit"]
        or not all(isinstance(row, dict) for row in rows)
        or (
            cursor is not None
            and (
                not isinstance(cursor, str)
                or len(json.dumps(cursor, ensure_ascii=False)) > 2048
            )
        )
    ):
        raise RuntimeError("Unexpected Karakeep bookmark page")
    return {"bookmarks": [_compact_row(row) for row in rows], "nextCursor": cursor}


def _bookmark(bookmark_id: str) -> str:
    if not isinstance(bookmark_id, str) or not re.fullmatch(
        r"[a-zA-Z0-9_-]+", bookmark_id
    ):
        raise ValueError("Invalid bookmark ID")
    return f"bookmarks/{bookmark_id}"


@register_tool(
    namespace="karakeep",
    tool_class="write",
    description="Save a web link. Returns id and created (false for an existing link). Use add_tags with the id to tag it.",
    examples=[
        'load_tool("karakeep.save_link")(url="https://example.org/article", note="Read later")'
    ],
)
def save_link(
    url: str, title: str | None = None, note: str | None = None
) -> dict[str, Any]:
    body = {"type": "link", "url": web_url(url)}
    if title is not None:
        body["title"] = title
    if note is not None:
        body["note"] = note
    return request("bookmarks", body=body)


@register_tool(
    namespace="karakeep",
    tool_class="read",
    description="List bookmarks newest first. Use compact=True for up to 16 link summaries. Follow nextCursor until null.",
    examples=['load_tool("karakeep.list_bookmarks")(limit=10)'],
)
def list_bookmarks(
    limit: int = 20, cursor: str | None = None, compact: bool = False
) -> dict[str, Any]:
    return _bookmarks("bookmarks", _page(limit, cursor), compact)


@register_tool(
    namespace="karakeep",
    tool_class="read",
    description="Search saved pages, titles and notes. Use compact=True for up to 16 link summaries. Follow nextCursor until null.",
    examples=['load_tool("karakeep.search_bookmarks")(query="solar panels")'],
)
def search_bookmarks(
    query: str, limit: int = 20, cursor: str | None = None, compact: bool = False
) -> dict[str, Any]:
    if not isinstance(query, str) or not query.strip():
        raise ValueError("Supply a search query")
    return _bookmarks("bookmarks/search", {"q": query, **_page(limit, cursor)}, compact)


@register_tool(
    namespace="karakeep",
    tool_class="read",
    description="Look up a bookmark by ID. Set include_content=True for the full saved page when available.",
    examples=[
        'load_tool("karakeep.get_bookmark")(bookmark_id="abc123", include_content=True)'
    ],
)
def get_bookmark(bookmark_id: str, include_content: bool = False) -> dict[str, Any]:
    return request(_bookmark(bookmark_id), params={"includeContent": include_content})


@register_tool(
    namespace="karakeep",
    tool_class="write",
    description="Attach tag names to a bookmark, creating missing tags. Keeps existing tags.",
    examples=[
        'load_tool("karakeep.add_tags")(bookmark_id="abc123", tags=["travel", "reading"])'
    ],
)
def add_tags(bookmark_id: str, tags: list[str]) -> dict[str, Any]:
    if (
        not isinstance(tags, list)
        or not tags
        or any(not isinstance(t, str) or not t.strip() for t in tags)
    ):
        raise ValueError("Supply a non-empty list of tag names")
    names = dict.fromkeys(t.strip() for t in tags)
    return request(
        _bookmark(bookmark_id) + "/tags", body={"tags": [{"tagName": t} for t in names]}
    )


@register_tool(
    namespace="karakeep",
    tool_class="read",
    description="List tags and usage counts. Pass nextCursor as cursor for the next page.",
    examples=['load_tool("karakeep.list_tags")(limit=20)'],
)
def list_tags(limit: int = 20, cursor: str | None = None) -> dict[str, Any]:
    return request("tags", params=_page(limit, cursor))
