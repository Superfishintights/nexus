"""Fixed GET endpoints, bounded responses and conservative state summaries."""

from __future__ import annotations

from datetime import datetime, timezone
import http.client
import json
import math
import os
from pathlib import Path
import re
import stat
import urllib.error
import urllib.parse
import urllib.request

from nexus.config import get_setting


MAX_RESPONSE_BYTES = 2 * 1024 * 1024
TIMEOUT_SECONDS = 10
ENTITY_ID = re.compile(r"[a-z0-9_]+\.[a-z0-9_]+\Z")
DOMAIN = re.compile(r"[a-z0-9_]+\Z")
NUMBER = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?\Z")
SENSITIVE = re.compile(r"(?:latitude|longitude|coordinate|location|geocod|geopos|gps|(?:^|[_ .-])(?:lat|lon|lng|pin|code|key)(?:$|[_ .-])|password|passwd|secret|token|credential|api[_ .-]?key|access[_ .-]?key|private[_ .-]?key|authorization|bearer)", re.I)
LOCATION_DOMAINS = frozenset({"device_tracker", "person", "zone", "geo_location"})
TEXT_DOMAINS = frozenset({"text", "input_text", "notification", "persistent_notification", "event"})
SAFE_STATES = frozenset({
    "on", "off", "unknown", "unavailable", "online", "offline", "connected", "disconnected",
    "home", "not_home", "open", "opening", "closed", "closing", "locked", "unlocked", "locking", "unlocking",
    "idle", "active", "inactive", "standby", "playing", "paused", "buffering", "streaming", "recording",
    "heat", "cool", "heat_cool", "auto", "dry", "fan_only", "heating", "cooling", "fan", "defrosting",
    "disarmed", "armed_home", "armed_away", "armed_night", "armed_vacation", "armed_custom_bypass", "pending", "arming", "triggered",
    "ok", "good", "healthy", "problem", "error", "warning", "failed", "running", "stopped", "charging", "docked", "cleaning", "returning",
    "above_horizon", "below_horizon", "clear-night", "cloudy", "exceptional", "fog", "hail", "lightning", "lightning-rainy", "partlycloudy", "pouring", "rainy", "snowy", "snowy-rainy", "sunny", "windy", "windy-variant",
})
SAFE_UNITS = frozenset({"°C", "°F", "K", "%", "W", "kW", "Wh", "kWh", "V", "mV", "A", "mA", "Hz", "kHz", "lx", "lm", "Pa", "hPa", "bar", "mbar", "psi", "s", "min", "h", "d", "ms", "B", "kB", "MB", "GB", "TB", "KiB", "MiB", "GiB", "TiB", "B/s", "kB/s", "MB/s", "Mbit/s", "Mbps", "dB", "dBm", "ppm", "ppb", "µg/m³", "mg/m³", "m³", "L", "mL", "L/min", "m³/h", "mm", "cm", "m", "km", "m/s", "km/h", "mph", "kg", "g"})
SAFE_DEVICE_CLASSES = frozenset({"temperature", "humidity", "pressure", "power", "energy", "battery", "voltage", "current", "frequency", "illuminance", "duration", "data_size", "data_rate", "signal_strength", "carbon_dioxide", "carbon_monoxide", "pm1", "pm10", "pm25", "volatile_organic_compounds", "water", "gas", "distance", "speed", "volume", "weight", "timestamp", "connectivity", "problem", "running", "power_factor", "occupancy", "motion", "door", "window", "opening", "lock", "moisture", "smoke", "safety", "sound", "plug", "cold", "heat", "update"})


class HomeAssistantError(RuntimeError):
    """A provider or configuration failure without provider response contents."""


class HomeAssistantNotConfigured(HomeAssistantError):
    pass


def observed_at() -> str:
    return datetime.now(timezone.utc).isoformat()


def validate_entity_id(value: str) -> str:
    if not isinstance(value, str) or len(value) > 255 or not ENTITY_ID.fullmatch(value):
        raise ValueError("entity_id must be a domain.object_id using lowercase letters, digits and underscores")
    return value


def validate_page(domain, limit, offset):
    if domain is not None and (not isinstance(domain, str) or len(domain) > 64 or not DOMAIN.fullmatch(domain)):
        raise ValueError("domain must be an exact lowercase Home Assistant domain")
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("limit must be an integer from 1 to 100")
    if type(offset) is not int or offset < 0:
        raise ValueError("offset must be a nonnegative integer")


def _timestamp(value):
    if not isinstance(value, str) or len(value) > 40:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.isoformat() if parsed.tzinfo is not None else None


def summarize_entity(value: dict, observed: str) -> dict:
    if not isinstance(value, dict):
        raise HomeAssistantError("Home Assistant returned an invalid entity record")
    try:
        entity_id = validate_entity_id(value.get("entity_id"))
    except ValueError:
        raise HomeAssistantError("Home Assistant returned an invalid entity ID") from None
    domain = entity_id.split(".", 1)[0]
    attributes = value.get("attributes")
    if not isinstance(attributes, dict):
        attributes = {}
    # Inspect names, never return their free-form values. Coordinate sensors often
    # store a single numeric latitude/longitude in state rather than attributes.
    hints = " ".join(str(item) for item in (
        entity_id, attributes.get("friendly_name", ""), attributes.get("device_class", ""),
        attributes.get("unit_of_measurement", ""), *attributes.keys(),
    ))
    sensitive = domain in LOCATION_DOMAINS | TEXT_DOMAINS or bool(SENSITIVE.search(hints))
    unit = attributes.get("unit_of_measurement")
    if str(unit or "").strip().lower() in {"°", "deg", "degree", "degrees", "°n", "°e", "°s", "°w"}:
        sensitive = True
    state = value.get("state")
    clean_state = None
    if not sensitive and isinstance(state, str) and len(state) <= 128:
        if state.lower() in SAFE_STATES:
            clean_state = state
        elif (domain in {"sensor", "number", "input_number", "counter"}
              and (unit is None or isinstance(unit, str) and unit in SAFE_UNITS)
              and NUMBER.fullmatch(state) and math.isfinite(float(state))):
            clean_state = state
        elif attributes.get("device_class") == "timestamp":
            clean_state = _timestamp(state)
    safe_attributes = {}
    if not sensitive:
        for field, allowed in (("unit_of_measurement", SAFE_UNITS), ("device_class", SAFE_DEVICE_CLASSES),
                               ("state_class", {"measurement", "total", "total_increasing"})):
            item = attributes.get(field)
            if isinstance(item, str) and item in allowed:
                safe_attributes[field] = item
    return {
        "entity_id": entity_id, "domain": domain, "state": clean_state,
        "state_redacted": clean_state is None, "attributes": safe_attributes,
        "last_changed": _timestamp(value.get("last_changed")),
        "last_updated": _timestamp(value.get("last_updated")), "observed_at": observed,
    }


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise HomeAssistantError("Home Assistant redirect refused")


class HomeAssistantClient:
    def __init__(self, base_url: str, token: str):
        if not isinstance(base_url, str) or any(character.isspace() for character in base_url):
            raise HomeAssistantError("HOMEASSISTANT_URL must be an absolute HTTP(S) service origin")
        try:
            parsed = urllib.parse.urlsplit(base_url)
            valid_port = parsed.port is None or 1 <= parsed.port <= 65535
        except ValueError:
            valid_port = False
            parsed = None
        if (not parsed or parsed.scheme not in {"http", "https"} or not parsed.hostname or not valid_port
                or parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path not in {"", "/"}):
            raise HomeAssistantError("HOMEASSISTANT_URL must be an absolute HTTP(S) service origin without credentials, path, query or fragment")
        if not isinstance(token, str) or not token or len(token) > 8192 or any(character.isspace() for character in token):
            raise HomeAssistantError("Home Assistant token file does not contain a valid token")
        self.base_url = base_url.rstrip("/")
        self._token = token

    def _get(self, path: str):
        allowed = path in {"/api/", "/api/config", "/api/states"}
        if not allowed and path.startswith("/api/states/"):
            allowed = bool(ENTITY_ID.fullmatch(path.removeprefix("/api/states/")))
        if not allowed:
            raise ValueError("Home Assistant endpoint is outside the read-only allowlist")
        request = urllib.request.Request(self.base_url + path, method="GET", headers={
            "Authorization": "Bearer " + self._token, "Accept": "application/json",
        })
        try:
            # Use a private opener. Neither redirects nor environment proxies may
            # move this bearer token away from the configured service origin.
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirects())
            with opener.open(request, timeout=TIMEOUT_SECONDS) as response:
                if response.status != 200:
                    raise HomeAssistantError("Home Assistant returned an unsuccessful response")
                raw = response.read(MAX_RESPONSE_BYTES + 1)
        except urllib.error.HTTPError as exc:
            raise HomeAssistantError(f"Home Assistant returned HTTP {exc.code}") from None
        except (urllib.error.URLError, OSError, TimeoutError, http.client.HTTPException):
            raise HomeAssistantError("Home Assistant connection failed") from None
        if len(raw) > MAX_RESPONSE_BYTES:
            raise HomeAssistantError("Home Assistant response exceeded the 2 MiB limit")
        try:
            return json.loads(raw)
        except (ValueError, UnicodeError):
            raise HomeAssistantError("Home Assistant returned invalid JSON") from None

    def health(self) -> dict:
        status = self._get("/api/")
        config = self._get("/api/config")
        if not isinstance(status, dict) or status.get("message") != "API running." or not isinstance(config, dict):
            raise HomeAssistantError("Home Assistant returned an unexpected health response")
        version = config.get("version")
        if not isinstance(version, str) or not re.fullmatch(r"[0-9]{4}\.[0-9]{1,2}\.[0-9]+(?:[ab][0-9]+|\.dev[0-9]+)?", version):
            version = None
        state = config.get("state")
        return {"status": "ok", "version": version,
                "core_state": state if isinstance(state, str) and state in {"RUNNING", "STARTING", "STOPPING", "NOT_RUNNING", "RECOVERY"} else None,
                "observed_at": observed_at()}

    def list_entities(self, *, domain=None, limit=50, offset=0) -> dict:
        validate_page(domain, limit, offset)
        response = self._get("/api/states")
        observed = observed_at()
        if not isinstance(response, list):
            raise HomeAssistantError("Home Assistant returned an invalid entity list")
        entities = [summarize_entity(value, observed) for value in response]
        if len({value["entity_id"] for value in entities}) != len(entities):
            raise HomeAssistantError("Home Assistant returned duplicate entity IDs")
        selected = sorted((value for value in entities if domain is None or value["domain"] == domain),
                          key=lambda value: value["entity_id"])
        page = selected[offset:offset + limit]
        next_offset = offset + len(page) if offset + len(page) < len(selected) else None
        return {"entities": page, "total_matches": len(selected), "offset": offset, "limit": limit,
                "next_offset": next_offset, "observed_at": observed}

    def get_entity(self, entity_id: str) -> dict:
        validate_entity_id(entity_id)
        response = self._get("/api/states/" + entity_id)
        result = summarize_entity(response, observed_at())
        if result["entity_id"] != entity_id:
            raise HomeAssistantError("Home Assistant returned a different entity")
        return result


def get_client() -> HomeAssistantClient:
    base_url = get_setting("HOMEASSISTANT_URL") or ""
    token_path = get_setting("HOMEASSISTANT_TOKEN_FILE") or ""
    if not base_url or not token_path:
        raise HomeAssistantNotConfigured("HOMEASSISTANT_URL and HOMEASSISTANT_TOKEN_FILE are required")
    if not Path(token_path).is_absolute():
        raise HomeAssistantError("HOMEASSISTANT_TOKEN_FILE must be an absolute protected file path")
    try:
        descriptor = os.open(token_path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | os.O_NONBLOCK)
        with os.fdopen(descriptor, "rb") as handle:
            metadata = os.fstat(handle.fileno())
            if not stat.S_ISREG(metadata.st_mode) or metadata.st_mode & 0o077:
                raise HomeAssistantError("Home Assistant token file must be a private regular file")
            raw = handle.read(8193)
        if len(raw) > 8192:
            raise HomeAssistantError("Home Assistant token file is too large")
        token = raw.decode("utf-8").strip()
    except (OSError, UnicodeError):
        raise HomeAssistantError("Unable to read protected Home Assistant token file") from None
    return HomeAssistantClient(base_url, token)
