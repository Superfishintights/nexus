"""Private configuration and fixed-account transport for owner messages."""
from __future__ import annotations

import json
from pathlib import Path
import re

from nexus.config import get_setting
from .client import (RoutedWahaClient, get_client, _OwnerReplyReadClient,
    _OwnerReplyPersonalClient)
from .owner_alert_client import OwnerAlertTransport, _private_file
from .owner_message_state import OwnerMessageService


def get_owner_message_client(session, *, receipt_only=False):
    if session != "shoresy":
        raise ValueError("Owner messages require explicit session=shoresy")
    enabled = get_setting("WAHA_SHORESY_OWNER_MESSAGE_ENABLED") == "true"
    config_path = get_setting("WAHA_SHORESY_OWNER_MESSAGE_CONFIG_FILE") or ""
    if not config_path:
        if enabled:
            raise ValueError("Enabled owner messages require a private configuration file")
        return OwnerMessageService()
    try:
        config = json.loads(_private_file(config_path, "Owner-message configuration"))
    except (OSError, json.JSONDecodeError):
        raise ValueError("Unable to read private owner-message configuration") from None
    if not isinstance(config, dict) or set(config) != {"owner_account_id", "shoresy_account_id", "ledger_path"}:
        raise ValueError("Owner-message configuration must contain exactly the documented fields")
    for field in ("owner_account_id", "shoresy_account_id"):
        if not isinstance(config[field], str) or not re.fullmatch(r"[1-9][0-9]{6,14}@c\.us", config[field]):
            raise ValueError("Owner-message identities must be exact phone-number account IDs")
    if config["owner_account_id"] == config["shoresy_account_id"]:
        raise ValueError("Owner messages require distinct personal owner and Shoresy identities")
    if not isinstance(config["ledger_path"], str) or not Path(config["ledger_path"]).is_absolute():
        raise ValueError("Owner-message ledger must use an absolute persistent path")
    if not enabled or receipt_only:
        # A local receipt read must remain available without network credentials or a live route.
        return OwnerMessageService(**config)
    routed = get_client("shoresy")
    if not isinstance(routed, RoutedWahaClient) or routed.read_only is not True or routed.logical_session != "shoresy" or routed.expected_me_id != config["shoresy_account_id"]:
        raise ValueError("Owner messages require the existing isolated read-only Shoresy route")
    dedicated = _OwnerReplyReadClient(base_url=routed.base_url, api_key=routed.api_key,
        timeout_s=min(routed.timeout_s, 20), logical_session="shoresy", backend_session=routed.backend_session,
        expected_me_id=routed.expected_me_id, read_only=True)
    personal = get_client("default")
    if isinstance(personal, RoutedWahaClient):
        raise ValueError("The personal default account must remain the existing primary route")
    personal_read = _OwnerReplyPersonalClient(base_url=personal.base_url, api_key=personal.api_key,
        timeout_s=min(personal.timeout_s, 20))
    transport = OwnerAlertTransport(dedicated, personal_read, config["owner_account_id"], config["shoresy_account_id"])
    return OwnerMessageService(transport, enabled=True, **config)
