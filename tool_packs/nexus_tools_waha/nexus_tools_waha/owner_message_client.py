"""Private configuration and fixed-account transport for owner messages."""
from __future__ import annotations

import json
from pathlib import Path
import re

from nexus.config import get_setting
from .client import (RoutedWahaClient, get_client, _require_owner_session, _OwnerReplyReadClient,
    _OwnerReplyPrimaryClient)
from .owner_alert_client import OwnerAlertTransport, _private_file, _sender_field
from .owner_message_state import OwnerMessageService


def get_owner_message_client(session, *, receipt_only=False):
    _require_owner_session(session)
    enabled = get_setting("WAHA_OWNER_MESSAGE_ENABLED") == "true"
    config_path = get_setting("WAHA_OWNER_MESSAGE_CONFIG_FILE") or ""
    if not config_path:
        if enabled:
            raise ValueError("Enabled owner messages require a private configuration file")
        return OwnerMessageService(session=session)
    try:
        config = json.loads(_private_file(config_path, "Owner-message configuration"))
    except (OSError, json.JSONDecodeError):
        raise ValueError("Unable to read private owner-message configuration") from None
    _sender_field(config, session)
    if not isinstance(config, dict) or set(config) != {"owner_account_id", "sender_account_id", "ledger_path"}:
        raise ValueError("Owner-message configuration must contain exactly the documented fields")
    for field in ("owner_account_id", "sender_account_id"):
        if not isinstance(config[field], str) or not re.fullmatch(r"[1-9][0-9]{6,14}@c\.us", config[field]):
            raise ValueError("Owner-message identities must be exact phone-number account IDs")
    if config["owner_account_id"] == config["sender_account_id"]:
        raise ValueError("Owner messages require distinct owner and sender identities")
    if not isinstance(config["ledger_path"], str) or not Path(config["ledger_path"]).is_absolute():
        raise ValueError("Owner-message ledger must use an absolute persistent path")
    if not enabled or receipt_only:
        # A local receipt read must remain available without network credentials or a live route.
        return OwnerMessageService(session=session, **config)
    routed = get_client(session)
    if not isinstance(routed, RoutedWahaClient) or routed.read_only is not True or routed.logical_session != session or routed.expected_me_id != config["sender_account_id"]:
        raise ValueError("Owner messages require an isolated read-only sender route")
    dedicated = _OwnerReplyReadClient(base_url=routed.base_url, api_key=routed.api_key,
        timeout_s=min(routed.timeout_s, 20), logical_session=session, backend_session=routed.backend_session,
        expected_me_id=routed.expected_me_id, read_only=True)
    primary = get_client("default")
    if isinstance(primary, RoutedWahaClient):
        raise ValueError("The owner must use the primary default route")
    primary_read = _OwnerReplyPrimaryClient(base_url=primary.base_url, api_key=primary.api_key,
        timeout_s=min(primary.timeout_s, 20))
    transport = OwnerAlertTransport(dedicated, primary_read, config["owner_account_id"], config["sender_account_id"])
    return OwnerMessageService(transport, session=session, enabled=True, **config)
