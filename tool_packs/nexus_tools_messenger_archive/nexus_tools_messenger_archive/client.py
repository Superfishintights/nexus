"""Fixed archive configuration and one read-only connection per operation."""

from pathlib import Path
from typing import Any

from nexus.config import get_setting
from nexus_tools_messenger_archive.store import ArchiveStore


_READ_OPERATIONS = frozenset(
    {"search", "get_message", "get_context", "list_chats", "coverage"}
)


def call_store(operation: str, **kwargs: Any) -> Any:
    """Dispatch an approved read without exposing paths or SQL to callers."""
    if operation not in _READ_OPERATIONS:
        raise ValueError("Unsupported archive operation")
    configured = get_setting("MESSENGER_ARCHIVE_DB_PATH")
    if not configured:
        raise ValueError("MESSENGER_ARCHIVE_DB_PATH is required")
    path = Path(configured)
    if not path.is_absolute() or not path.is_file():
        raise ValueError(
            "MESSENGER_ARCHIVE_DB_PATH must identify an existing absolute file"
        )
    store = ArchiveStore(path, readonly=True)
    try:
        return getattr(store, operation)(**kwargs)
    finally:
        store.close()
