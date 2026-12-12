"""Apply workflow options using their dedicated public API operations."""
from typing import Any

from .client import N8NClient


def resolve_tag_ids(client: N8NClient, values: list[str]) -> list[str]:
    """Accept the IDs and names supported by the create_workflow interface."""
    cursor = None
    ids = set()
    names = {}
    while True:
        page = client._make_request("tags", query_params={"limit": 250, "cursor": cursor})
        for tag in page["data"]:
            ids.add(tag["id"])
            names[tag["name"]] = tag["id"]
        cursor = page.get("nextCursor")
        if not cursor:
            break
    for value in values:
        if value not in ids and value not in names:
            raise ValueError(f"Unknown workflow tag: {value}")
    return [value if value in ids else names[value] for value in values]


def apply_workflow_options(client: N8NClient, workflow: dict[str, Any],
                           tags: list[str] | None, active: bool | None) -> dict[str, Any]:
    if tags is None and active is None:
        return workflow
    endpoint = f"workflows/{workflow['id']}"
    try:
        if tags is not None:
            workflow["tags"] = client._make_request(
                f"{endpoint}/tags", method="PUT", data=[{"id": tag} for tag in tags]
            )
        if active is not None and active != workflow.get("active"):
            action = "activate" if active else "deactivate"
            workflow.update(client._make_request(f"{endpoint}/{action}", method="POST"))
    except Exception as exc:
        raise RuntimeError(f"Workflow {workflow['id']} was saved. Check its tags and active state before retrying: {exc}") from exc
    return workflow
