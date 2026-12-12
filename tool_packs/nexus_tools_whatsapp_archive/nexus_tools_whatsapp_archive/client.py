"""One read-only connection per operation; no write or caller-selected path API."""
from pathlib import Path
from typing import Any

from nexus.config import get_setting
from nexus_tools_whatsapp_archive.store import ArchiveStore


def call_store(operation: str, **kwargs: Any) -> Any:
    if operation not in {"search", "get_context", "get_message", "list_chats", "coverage", "changes"}:
        raise ValueError("Unsupported archive operation")
    configured = get_setting("WHATSAPP_ARCHIVE_DB_PATH")
    if not configured:
        raise ValueError("WHATSAPP_ARCHIVE_DB_PATH is required")
    path = Path(configured)
    if not path.is_absolute() or not path.is_file():
        raise ValueError("WHATSAPP_ARCHIVE_DB_PATH must identify an existing absolute file")
    store = ArchiveStore(path, readonly=True)
    try:
        return getattr(store, operation)(**kwargs)
    finally:
        store.close()
