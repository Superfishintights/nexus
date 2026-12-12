"""Three registered tools with no Home Assistant control operations."""

from nexus.tool_registry import register_tool

from . import client


@register_tool(
    namespace="homeassistant", aliases=[], tool_class="read",
    description="Read Home Assistant API health, Core version and observed_at UTC using configured HOMEASSISTANT_URL and protected HOMEASSISTANT_TOKEN_FILE. Returns status=disabled when either setting is absent. Returns selected fields only; no location or raw configuration. Errors are sanitized. This pack performs GET requests only; its account token may have broader server permissions.",
    examples=['load_tool("homeassistant.get_health")()'],
)
def get_health() -> dict:
    try:
        selected = client.get_client()
    except client.HomeAssistantNotConfigured:
        return {"status": "disabled", "reason": "homeassistant_not_configured", "observed_at": client.observed_at()}
    return selected.health()


@register_tool(
    namespace="homeassistant", aliases=[], tool_class="read",
    description="List compact Home Assistant entities, optionally filtering an exact domain such as sensor. limit=1..100, offset>=0. Returns entities sorted by entity_id, total_matches, next_offset and observed_at UTC. State and attribute values use allowlists; sensitive location/credential entities, URLs and arbitrary text states are redacted. Each record includes last_changed and last_updated when valid. Fresh fetches can change between pages; observation time is not proof of device freshness. GET only.",
    examples=['load_tool("homeassistant.list_entities")(domain="sensor", limit=25, offset=0)'],
)
def list_entities(*, domain: str | None = None, limit: int = 50, offset: int = 0) -> dict:
    client.validate_page(domain, limit, offset)
    return client.get_client().list_entities(domain=domain, limit=limit, offset=offset)


@register_tool(
    namespace="homeassistant", aliases=[], tool_class="read",
    description="Read one exact Home Assistant entity_id such as sensor.living_room_temperature. Returns compact allowed state/attributes, state_redacted, last_changed, last_updated and observed_at UTC. Coordinates, credential fields, URLs and arbitrary text states are withheld. Missing or inaccessible entities raise a sanitized HTTP error. Observation time does not establish sensor freshness. No controls or service calls.",
    examples=['load_tool("homeassistant.get_entity")("sensor.living_room_temperature")'],
)
def get_entity(entity_id: str) -> dict:
    client.validate_entity_id(entity_id)
    return client.get_client().get_entity(entity_id)
