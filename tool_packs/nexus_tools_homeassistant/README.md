# Home Assistant read tools

This pack adds three `homeassistant.*` tools. It uses only fixed REST GET endpoints. It does not call services, control devices, run automations, render templates, stream events or change Home Assistant configuration.

| Tool | Contract |
| --- | --- |
| `homeassistant.get_health()` | Returns `status`, Core `version`, `core_state` and UTC `observed_at`. If either required setting is absent, returns `status="disabled"` and `reason="homeassistant_not_configured"`. |
| `homeassistant.list_entities(*, domain=None, limit=50, offset=0)` | Filters an exact domain, sorts by `entity_id`, and returns `entities`, `total_matches`, `offset`, `limit`, `next_offset` and `observed_at`. Limit is 1 to 100. Offset is nonnegative. |
| `homeassistant.get_entity(entity_id)` | Reads one exact `domain.object_id`. Returns the compact record below. Missing or inaccessible entities raise a sanitized HTTP error. |

There are three canonical tools, no aliases and no placeholders. All three have the Nexus `read` class.

## Configuration

Install `nexus-tools-homeassistant` with the Nexus runtime and include `nexus_tools_homeassistant` in its `NEXUS_TOOL_PACKAGES`. Configure these two settings through the deployment's protected configuration:

```dotenv
HOMEASSISTANT_URL=http://homeassistant.internal:8123
HOMEASSISTANT_TOKEN_FILE=/run/secrets/homeassistant_api_token
```

The example host and path are placeholders. The URL must be the verified service origin, with no embedded credentials, path, query or fragment. HTTP is supported for the private service network. HTTPS uses the standard certificate checks. The token file must be an absolute, readable regular file without group or other permissions, usually mode `0600` or `0400`. Symlinks are refused. The file is read on each call so token rotation does not require a client cache reset. Token contents are never returned or logged by the pack.

Without both settings, entity reads fail before network access. An invalid configured URL or token file raises a configuration error. The pack performs no network or credential reads on import or catalog discovery.

Use a dedicated nonadministrator account if the Home Assistant owner provides one. The pack restricts its own requests to reads. A nonadministrator token is not necessarily read-only at the server, and this package does not change the account's permissions.

## Returned fields and privacy

Each entity record contains only:

```json
{
  "entity_id": "sensor.living_room_temperature",
  "domain": "sensor",
  "state": "21.5",
  "state_redacted": false,
  "attributes": {"device_class": "temperature", "unit_of_measurement": "°C"},
  "last_changed": "2026-11-06T20:00:00+00:00",
  "last_updated": "2026-11-06T20:01:00+00:00",
  "observed_at": "2026-11-06T21:15:00+00:00"
}
```

Allowed attributes are selected recognized values of `device_class`, `unit_of_measurement` and `state_class`. Raw attributes, friendly names, context, camera tokens, image URLs, addresses and raw Core configuration are never copied. Health retains only a recognized version and Core state.

States are limited to known status words, finite numeric measurement states with known or absent units, and valid timestamp sensor states. Arbitrary text and URL states return `state=null` with `state_redacted=true`. Text and location domains are withheld. Entity IDs and metadata indicating coordinates or credentials also suppress the state and attributes, including sensors whose latitude or longitude is stored directly in `state`. Unknown units suppress numeric states. This is conservative filtering, not a way to infer the meaning of every custom numeric sensor. A custom sensor with no identifying metadata can still require explicit review before use.

`observed_at` is when Nexus received the response. It does not prove that the device recently reported. `last_changed` and `last_updated` retain valid timezone-aware provider timestamps, otherwise they are null. A long unchanged state can be legitimate; this pack does not invent a stale threshold. `unknown` and `unavailable` remain visible for nonsensitive entities.

The provider returns the whole visible state list. The client caps that response at 2 MiB before parsing, filters it locally and returns at most 100 records. Larger provider responses fail clearly. Every page is a new fetch, so additions or removals between calls may shift offsets. There is no snapshot cursor or polling process.

Requests time out after 10 seconds. A private opener rejects redirects and ignores environment proxies to keep the bearer header at the configured service. Provider response bodies and transport details are excluded from errors. Entity reads cannot accept arbitrary paths or endpoints.

## Validation and source

Run the synthetic tests from the Nexus repository:

```bash
.venv/bin/python -m pytest tool_packs/nexus_tools_homeassistant/tests -q
```

Tests cover fixed GETs, discovery without imports or network calls, redaction, coordinate states, pagination, timestamps, token files, redirect refusal, sanitized errors and response limits. They do not use a live Home Assistant account.

The endpoint contract follows the [official Home Assistant REST API documentation](https://contributors.home-assistant.io/core/internals/rest-api/), checked on 6 November 2026. The client uses `/api/`, `/api/config`, `/api/states` and `/api/states/<entity_id>` only. It deliberately omits the raw configuration fields from tool output.
