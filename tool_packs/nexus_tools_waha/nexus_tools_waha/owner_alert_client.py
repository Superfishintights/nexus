"""Private intent reads and fixed-account alert transport/configuration."""
from __future__ import annotations

import ipaddress
import json
import os
from pathlib import Path
import re
import stat
import urllib.error
import urllib.parse
import urllib.request

from nexus.config import get_setting
from .client import (WahaClient, RoutedWahaClient, get_client, _require_owner_session,
    _OwnerReplyReadClient, _OwnerReplyPrimaryClient, _OwnerReplyTransport)
from .owner_alert_state import OwnerAlertService
from .owner_reply_state import message_id, validate_request_id


class _NoIntentRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, "Private intent redirect refused", headers, fp)


def _private_file(path_value, label):
    path = Path(path_value)
    if not path.is_absolute():
        raise ValueError(f"{label} must use an absolute private path")
    metadata = path.lstat()
    if not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != os.geteuid() or metadata.st_mode & 0o077:
        raise ValueError(f"{label} must be a private regular file owned by this runtime")
    return path.read_text()


def _private_origin(value):
    parsed = urllib.parse.urlsplit(value)
    try:
        address = ipaddress.ip_address(parsed.hostname or "")
    except ValueError:
        raise ValueError("Alert intent source must use a private or loopback IP address") from None
    allowed = address.is_loopback or any(address in net for net in (
        ipaddress.ip_network("10.0.0.0/8"), ipaddress.ip_network("172.16.0.0/12"),
        ipaddress.ip_network("192.168.0.0/16"), ipaddress.ip_network("fc00::/7")))
    if parsed.scheme not in {"http", "https"} or not allowed or parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path not in {"", "/"}:
        raise ValueError("Alert intent source must be a private HTTP origin without credentials or path")
    return value.rstrip("/")


class AlertIntentSource:
    def __init__(self, base_url, token):
        self.base_url = _private_origin(base_url)
        if not isinstance(token, str) or not token or any(c in token for c in "\r\n"):
            raise ValueError("A dedicated private alert-intent token is required")
        self.token = token

    def _get(self, alert_id, suffix=""):
        validate_request_id(alert_id)
        path = "/v1/private/owner-alert-intents/" + urllib.parse.quote(alert_id, safe="") + suffix
        request = urllib.request.Request(self.base_url + path,
            headers={"Authorization": "Bearer " + self.token, "Accept": "application/json"}, method="GET")
        try:
            with urllib.request.build_opener(_NoIntentRedirects()).open(request, timeout=15) as response:
                raw = response.read(65537)
            if len(raw) > 65536:
                raise ValueError("Trusted alert intent exceeds its bounded size")
            result = json.loads(raw)
            if not isinstance(result, dict):
                raise ValueError("Trusted alert intent must be an object")
            return result
        except urllib.error.HTTPError as exc:
            raise ValueError(f"Trusted alert intent fetch failed with HTTP {exc.code}") from None
        except urllib.error.URLError:
            raise ValueError("Trusted alert intent source is unavailable") from None

    def fetch(self, alert_id):
        return self._get(alert_id)

    def verify_eligibility(self, alert_id):
        result = self._get(alert_id, "/eligibility")
        if result.get("eligible") is not True:
            raise ValueError("Trusted alert intent is no longer eligible")



class OwnerAlertTransport:
    def __init__(self, routed, primary, owner_account_id, sender_account_id):
        self.routed = routed
        self.owner_account_id = owner_account_id
        # Reuse existing account-only guards. No incoming-message origin is fabricated.
        self.account_guard = _OwnerReplyTransport(routed, primary, owner_account_id, sender_account_id)

    def verify_accounts(self):
        self.account_guard._accounts()

    def submit_text(self, text, *, before_submit=None):
        self.verify_accounts()
        if before_submit is not None:
            before_submit()
        response = WahaClient.request(self.routed, "POST", "/api/sendText", body={
            "session": self.routed.backend_session, "chatId": self.owner_account_id,
            "text": text, "linkPreview": False})
        outgoing = message_id(response.get("id") if isinstance(response, dict) else None)
        if not outgoing.startswith("true_") or not self.account_guard._same_person(outgoing.split("_")[1], self.owner_account_id):
            raise ValueError("WAHA did not return an outgoing configured-owner receipt")
        return {"id": outgoing}


def _sender_field(config, session):
    """Retain an older producer's exact wire field and immutable digest."""
    legacy = session + "_account_id"
    if (isinstance(config, dict) and legacy not in {"owner_account_id", "sender_account_id"}
            and legacy in config and "sender_account_id" not in config):
        config["sender_account_id"] = config.pop(legacy)
        return legacy
    return "sender_account_id"


def get_owner_alert_client(session):
    _require_owner_session(session)
    enabled = get_setting("WAHA_OWNER_ALERT_ENABLED") == "true"
    config_path = get_setting("WAHA_OWNER_ALERT_CONFIG_FILE") or ""
    if not config_path:
        if enabled:
            raise ValueError("Enabled owner alerts require a private configuration file")
        return OwnerAlertService(session=session)
    try:
        config = json.loads(_private_file(config_path, "Owner-alert configuration"))
    except (OSError, json.JSONDecodeError):
        raise ValueError("Unable to read private owner-alert configuration") from None
    sender_field = _sender_field(config, session)
    required = {"owner_chat_id", "owner_sender_id", "owner_account_id", "sender_account_id",
        "policy_version", "ledger_path", "intent_base_url", "intent_token_file"}
    if not isinstance(config, dict) or set(config) != required:
        raise ValueError("Owner-alert configuration must contain exactly the documented fields")
    for field in ("owner_chat_id", "owner_sender_id", "owner_account_id", "sender_account_id"):
        if not isinstance(config[field], str) or not re.fullmatch(r"[1-9][0-9]{6,14}@c\.us", config[field]):
            raise ValueError("Owner-alert identities must be exact phone-number account IDs")
    if not config["owner_chat_id"] == config["owner_sender_id"] == config["owner_account_id"] or config["owner_account_id"] == config["sender_account_id"]:
        raise ValueError("Owner alert identities must bind the owner and distinct sender account")
    if not isinstance(config["policy_version"], str) or not config["policy_version"] or len(config["policy_version"]) > 128:
        raise ValueError("Owner-alert policy_version must be a nonempty bounded string")
    if not isinstance(config["ledger_path"], str) or not Path(config["ledger_path"]).is_absolute():
        raise ValueError("Owner-alert ledger must use an absolute persistent path")
    service_args = {k: config[k] for k in ("owner_chat_id", "owner_sender_id", "owner_account_id",
        "sender_account_id", "policy_version", "ledger_path")}
    service_args["sender_field"] = sender_field
    if not enabled:
        # Receipts remain readable even if auth/WAHA is temporarily unavailable.
        return OwnerAlertService(session=session, **service_args)
    source = AlertIntentSource(config["intent_base_url"], _private_file(config["intent_token_file"], "Alert-intent token").strip())
    routed = get_client(session)
    if not isinstance(routed, RoutedWahaClient) or routed.read_only is not True or routed.logical_session != session or routed.expected_me_id != config["sender_account_id"]:
        raise ValueError("Owner alerts require an isolated read-only sender route")
    dedicated = _OwnerReplyReadClient(base_url=routed.base_url, api_key=routed.api_key,
        timeout_s=min(routed.timeout_s, 20), logical_session=session, backend_session=routed.backend_session,
        expected_me_id=routed.expected_me_id, read_only=True)
    primary = get_client("default")
    if isinstance(primary, RoutedWahaClient):
        raise ValueError("The owner must use the primary default route")
    primary_read = _OwnerReplyPrimaryClient(base_url=primary.base_url, api_key=primary.api_key,
        timeout_s=min(primary.timeout_s, 20))
    transport = OwnerAlertTransport(dedicated, primary_read, config["owner_account_id"], config["sender_account_id"])
    return OwnerAlertService(transport, source, session=session, enabled=True, **service_args)
