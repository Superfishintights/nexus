"""Bounded operations on one Gramps Web tree."""

from __future__ import annotations

import base64
import binascii
import re
from typing import Any

from nexus.tool_registry import register_tool

from .client import get_client

_COLLECTIONS = {
    "person": "people",
    "family": "families",
    "event": "events",
    "place": "places",
    "source": "sources",
    "citation": "citations",
    "note": "notes",
    "repository": "repositories",
    "media": "media",
    "tag": "tags",
}
_RESERVED = {
    "handle",
    "gramps_id",
    "change",
    "_class",
    "path",
    "checksum",
    "mime",
    "family_list",
    "parent_family_list",
    "profile",
    "extended",
    "backlinks",
}
_MEDIA = {
    "image/jpeg": b"\xff\xd8\xff",
    "image/png": b"\x89PNG\r\n\x1a\n",
    "application/pdf": b"%PDF-",
}


def _collection(kind: str) -> str:
    if not isinstance(kind, str) or kind not in _COLLECTIONS:
        raise ValueError("Use a singular kind from " + ", ".join(_COLLECTIONS))
    return _COLLECTIONS[kind] + "/"


def _path(kind: str, handle: str) -> str:
    if not isinstance(handle, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", handle):
        raise ValueError("Expected a Gramps handle")
    return _collection(kind) + handle


def _page(path: str, page: int, limit: int, params: dict) -> dict:
    if (
        type(page) is not int
        or page < 1
        or type(limit) is not int
        or not 1 <= limit <= 100
    ):
        raise ValueError("Use a positive page number and a limit between 1 and 100")
    items, headers = get_client().request(
        path, params={**params, "page": page, "pagesize": limit}
    )
    if not isinstance(items, list):
        raise RuntimeError("Unexpected Gramps collection response")
    count = headers.get("X-Total-Count")
    return {"items": items, "page": page, "total": int(count) if count else None}


def _fields(data: dict) -> None:
    if not isinstance(data, dict) or not data or _RESERVED.intersection(data):
        raise ValueError(
            "Supply Gramps fields without system fields. Set family membership on a family."
        )


def _merge(current: dict, changes: dict) -> None:
    # Only append relationships. A partial edit must never remove earlier evidence.
    for key, value in changes.items():
        if key not in current:
            raise ValueError(f"Unknown Gramps field {key}")
        old = current[key]
        if isinstance(old, list) and key != "dateval":
            if not isinstance(value, list):
                raise ValueError(f"Supply a list for {key}")
            for item in value:
                if (
                    isinstance(item, dict)
                    and "ref" in item
                    and any(
                        isinstance(x, dict) and x.get("ref") == item["ref"] for x in old
                    )
                ):
                    raise ValueError(f"Reference already present in {key}")
                if item not in old:
                    old.append(item)
        elif isinstance(old, dict) and isinstance(value, dict):
            _merge(old, value)
        elif (
            isinstance(old, dict)
            or value is None
            or key == "_class"
            or (key == "private" and old and value is not True)
            or (key in {"father_handle", "mother_handle"} and old and value != old)
        ):
            raise ValueError(f"Cannot replace {key} this way. Review it in Gramps Web.")
        else:
            current[key] = value


def _receipt(transaction: list) -> dict:
    if not isinstance(transaction, list) or not transaction:
        raise RuntimeError(
            "Unexpected Gramps transaction. Verify the tree before retrying."
        )
    return {
        "changes": [
            {
                "action": item["type"],
                "kind": item["_class"].lower(),
                "handle": item["handle"],
                "gramps_id": (item.get("new") or {}).get("gramps_id"),
            }
            for item in transaction
        ]
    }


@register_tool(
    namespace="gramps",
    tool_class="read",
    description="Check the configured Gramps tree, software versions, search status and object counts.",
    examples=['load_tool("gramps.get_metadata")()'],
)
def get_metadata() -> dict[str, Any]:
    data, _ = get_client().request("metadata/")
    return {
        k: data[k]
        for k in ("database", "gramps", "gramps_webapi", "object_counts", "search")
        if k in data
    }


@register_tool(
    namespace="gramps",
    tool_class="read",
    description="Search the family tree. Optional kind is person, family, event, source, citation, place, repository, media, tag or note.",
    examples=['load_tool("gramps.search")(query="Example", kind="person")'],
)
def search(
    query: str, kind: str | None = None, page: int = 1, limit: int = 20
) -> dict[str, Any]:
    if not isinstance(query, str) or not query.strip() or len(query) > 500:
        raise ValueError("Supply a search query of up to 500 characters")
    params = {"query": query}
    if kind is not None:
        _collection(kind)
        params["type"] = kind
    return _page("search/", page, limit, params)


@register_tool(
    namespace="gramps",
    tool_class="read",
    description="Page through Gramps records by singular kind or look up a display ID such as I0001. Use handle for edits.",
    examples=['load_tool("gramps.list_objects")(kind="person", gramps_id="I0001")'],
)
def list_objects(
    kind: str, page: int = 1, limit: int = 20, gramps_id: str | None = None
) -> dict[str, Any]:
    params = {"gramps_id": gramps_id} if gramps_id else {}
    return _page(_collection(kind), page, limit, params)


@register_tool(
    namespace="gramps",
    tool_class="read",
    description="Read a Gramps record by singular kind and handle, including its current etag for a guarded update.",
    examples=['load_tool("gramps.get_object")(kind="person", handle="example123")'],
)
def get_object(kind: str, handle: str) -> dict[str, Any]:
    path = _path(kind, handle)
    obj, headers = get_client().request(path)
    if not isinstance(obj, dict) or obj.get("handle") != handle:
        raise RuntimeError("Unexpected Gramps record")
    return {"object": obj, "etag": headers.get("ETag")}


@register_tool(
    namespace="gramps",
    tool_class="write",
    description="Create a Gramps record with native JSON fields. Use singular kind and existing handles for links. Set relatives on family, evidence on citation_list. Verify before retrying.",
    examples=[
        'load_tool("gramps.create_object")(kind="person", data={"primary_name":{"first_name":"Alex","surname_list":[{"surname":"Example"}]}})',
        'load_tool("gramps.create_object")(kind="note", data={"text":{"string":"Fictional research note"}})',
    ],
)
def create_object(kind: str, data: dict[str, Any]) -> dict[str, Any]:
    path = _collection(kind)
    if kind == "media":
        raise ValueError("Use upload_media to create a media object")
    _fields(data)
    transaction, _ = get_client().request(path, "POST", json=data)
    return _receipt(transaction)


@register_tool(
    namespace="gramps",
    tool_class="write",
    description="Edit one Gramps record after get_object. Pass its exact etag. Nested objects merge. Lists append links, except dateval which is replaced. Use family for parent or child links.",
    examples=[
        'load_tool("gramps.update_object")(kind="person",handle="person123",etag=etag,changes={"citation_list":["citation456"]})'
    ],
)
def update_object(
    kind: str, handle: str, etag: str, changes: dict[str, Any]
) -> dict[str, Any]:
    path = _path(kind, handle)
    _fields(changes)
    record = get_object(kind, handle)
    if not isinstance(etag, str) or not etag or etag != record["etag"]:
        raise ValueError(
            "Gramps record changed or missing etag. Read it again before editing."
        )
    obj = record["object"]
    _merge(obj, changes)
    transaction, _ = get_client().request(
        path, "PUT", json=obj, headers={"If-Match": etag}
    )
    return _receipt(transaction)


@register_tool(
    namespace="gramps",
    tool_class="write",
    description="Upload one authorised JPEG, PNG or PDF as base64 (up to 8 MiB decoded). Attach the resulting handle separately via media_list.",
    examples=[
        'load_tool("gramps.upload_media")(content_base64=encoded_image, mime_type="image/jpeg")'
    ],
)
def upload_media(content_base64: str, mime_type: str) -> dict[str, Any]:
    if (
        mime_type not in _MEDIA
        or not isinstance(content_base64, str)
        or len(content_base64) > 11_184_812
    ):
        raise ValueError("Expected a JPEG, PNG or PDF up to 8 MiB")
    try:
        content = base64.b64decode(content_base64, validate=True)
    except (binascii.Error, ValueError):
        raise ValueError("Use plain base64 without a data URI") from None
    if not content.startswith(_MEDIA[mime_type]) or len(content) > 8 * 1024 * 1024:
        raise ValueError("Content does not match the requested format or size")
    transaction, _ = get_client().request(
        "media/", "POST", content=content, headers={"Content-Type": mime_type}
    )
    return _receipt(transaction)
