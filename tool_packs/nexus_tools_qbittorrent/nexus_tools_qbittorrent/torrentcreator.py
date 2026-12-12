"""qBittorrent torrent creation tools."""

from typing import Any, Optional

from nexus.tool_registry import register_tool

from .client import get_client


@register_tool(
    namespace="qbittorrent",
    description="Create a .torrent from a server path. Set start_seeding explicitly to control sharing.",
    examples=["qbittorrent.torrent_creator_add_task(...)"],
    tool_class="write",
)
def torrent_creator_add_task(
    source_path: str,
    start_seeding: bool,
    torrent_file_path: Optional[str] = None,
    private: Optional[bool] = None,
    format: Optional[str] = None,
    optimize_alignment: Optional[bool] = None,
    padded_file_size_limit: Optional[int] = None,
    piece_size: Optional[int] = None,
    comment: Optional[str] = None,
    source: Optional[str] = None,
    trackers: Optional[str] = None,
    url_seeds: Optional[str] = None,
) -> Any:
    return get_client().post("torrentcreator/addTask", {
        "sourcePath": source_path,
        "startSeeding": start_seeding,
        "torrentFilePath": torrent_file_path,
        "private": private,
        "format": format,
        "optimizeAlignment": optimize_alignment,
        "paddedFileSizeLimit": padded_file_size_limit,
        "pieceSize": piece_size,
        "comment": comment,
        "source": source,
        "trackers": trackers,
        "urlSeeds": url_seeds,
    })


@register_tool(
    namespace="qbittorrent",
    description="Get the status of one torrent creation task or all tasks.",
    examples=["qbittorrent.torrent_creator_get_status(...)"],
    tool_class="read",
)
def torrent_creator_get_status(task_id: Optional[str] = None) -> Any:
    return get_client().get("torrentcreator/status", {"taskID": task_id})


@register_tool(
    namespace="qbittorrent",
    description="Return the .torrent file for a completed creation task as base64.",
    examples=["qbittorrent.torrent_creator_get_file(...)"],
    tool_class="read",
)
def torrent_creator_get_file(task_id: str) -> Any:
    return get_client().get("torrentcreator/torrentFile", {"taskID": task_id})


@register_tool(
    namespace="qbittorrent",
    description="Remove a creation task and its temporary output when applicable.",
    examples=["qbittorrent.torrent_creator_delete_task(...)"],
    tool_class="destructive",
)
def torrent_creator_delete_task(task_id: str) -> Any:
    return get_client().post("torrentcreator/deleteTask", {"taskID": task_id})
