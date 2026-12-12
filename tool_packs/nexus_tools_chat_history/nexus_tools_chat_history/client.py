"""Fixed private archive paths and contact mappings for unified retrieval."""
import json
from pathlib import Path
from typing import Any

from nexus.config import get_setting
from nexus_tools_chat_history.search import search, validate_contacts


def call_search(**kwargs: Any) -> dict:
    """Keep archive paths and private identity configuration out of tool inputs."""
    settings = {"messenger_db_path": "MESSENGER_ARCHIVE_DB_PATH",
                "whatsapp_db_path": "WHATSAPP_ARCHIVE_DB_PATH"}
    selected = kwargs.get("platform", "all")
    paths = {}
    for argument, setting in settings.items():
        platform = argument.split("_", 1)[0]
        if selected not in ("all", platform):
            continue
        value = get_setting(setting)
        if not value:
            raise ValueError(f"{setting} is required for the selected platform")
        path = Path(value)
        if not path.is_absolute() or not path.is_file():
            raise ValueError(f"{setting} must identify an existing absolute file")
        paths[argument] = path
    if kwargs.get("contact") is None:
        default_contact = get_setting("CHAT_HISTORY_DEFAULT_CONTACT")
        if not default_contact:
            raise ValueError("Specify contact or configure CHAT_HISTORY_DEFAULT_CONTACT")
        kwargs["contact"] = default_contact
    raw = get_setting("CHAT_HISTORY_CONTACTS_JSON") or "{}"
    try:
        contacts = validate_contacts(json.loads(raw))
    except (TypeError, json.JSONDecodeError) as error:
        raise ValueError("CHAT_HISTORY_CONTACTS_JSON must be a valid contact mapping") from error
    return search(**kwargs, **paths, contacts=contacts)
