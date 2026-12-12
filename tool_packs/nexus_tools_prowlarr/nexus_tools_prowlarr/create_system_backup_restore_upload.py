"""prowlarr tool: create_system_backup_restore_upload."""

from __future__ import annotations

from typing import Any, Dict, Optional

from nexus.tool_registry import register_tool

from .client import get_client


@register_tool(
    namespace="prowlarr",
    description="Restore a Prowlarr backup. Supply the ZIP archive as base64 in body['backup_base64'].",
    examples=[
        'load_tool("prowlarr.create_system_backup_restore_upload")(body={"backup_base64": zip_base64})',
    ],
    aliases=[],
    tool_class="destructive",
)
def create_system_backup_restore_upload(params: Optional[Dict[str, Any]] = None, body: Optional[Any] = None) -> Any:
    """POST /api/v1/system/backup/restore/upload."""
    client = get_client()
    return client.post('system/backup/restore/upload', body=body, params=params)
