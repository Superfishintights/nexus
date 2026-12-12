"""Compact Home Assistant status and entity reads without control actions."""

NEXUS_NAMESPACES = [{"name": "homeassistant", "display_name": "Home Assistant", "description": "Read compact Home Assistant health and entity states with observation timestamps. Selected fields only; coordinates, credentials, URLs and arbitrary text states are withheld. No device controls, service calls, automations or streams."}]

__all__: list[str] = []
