# Adding a Python tool pack

Check the caller's [gateway](../docs/gateway.md) first. Use `list_tool_namespaces`
or `search_tools` with `compact=true` and the service namespace. Follow
`nextOffset` and inspect likely matches with `get_tool`. An absent result may
reflect the active profile. Check `access_status` if available before adding
a replacement.

## Layout and discovery

```text
tool_packs/nexus_tools_acme/
  pyproject.toml
  nexus_tools_acme/
    __init__.py
    client.py
    api.py
```

Use a neighbouring pack as the packaging example. Add literal metadata to
`__init__.py` so clients can find the service by purpose.

```python
NEXUS_NAMESPACES = [{
    "name": "acme",
    "display_name": "Acme",
    "description": "Look up widgets and their availability.",
}]
```

Nexus scans Python source without importing each provider. Put registrations in
`api.py` or split them into modules by domain for lazy loading. Discovery skips
`__init__.py`, `test_*.py` and `*_test.py`. Keep imports free of network calls.
Source checkouts refresh changed metadata. Restart immutable deployments to
load changed code.

Use literal decorator values for `namespace`, `name`, `description`, `examples`,
`aliases` and `tool_class`. A tool's canonical name is its namespace and function
name joined by a dot unless `name` overrides the function name. Preserve public
names, aliases, argument order, defaults and return shapes across refreshes.
Check collisions across all configured packs.

## Review effects

Review the actual operation, including optional arguments. A lookup may have
side effects such as marking a message read. An optional alert can turn a lookup
into a send. Declare the strongest effect or split the operations while keeping
the old call compatible.

| Literal class | Intended effect |
| --- | --- |
| `read` | Retrieve data without changing it |
| `write` | Create, edit, submit or send |
| `destructive` | Delete or perform a destructive replacement |
| `admin` | Change access, credentials or administrative state |
| `utility` | Perform a local helper operation |

A generated name or HTTP method cannot establish the effect. Broad restricted
grants can exclude inferred classes. A declared read still needs separate
approval for parallel execution. Check `batchRead` on the full `get_tool`
response. Provider worker reuse has its own opt-in. Never assume an operation
can share state across accounts.

## Minimal tool template

```python
from __future__ import annotations

from typing import Any, Dict

from nexus.tool_registry import register_tool

from .client import get_client


@register_tool(
    namespace="acme",
    tool_class="read",
    description="Look up a widget by ID.",
    examples=[
        'load_tool("acme.get_widget")("W-123")',
    ],
)
def get_widget(widget_id: str) -> Dict[str, Any]:
    """Return the widget record."""
    client = get_client()
    return client.get_widget(widget_id)
```

## Shared HTTP client

Read configuration through `nexus.config.get_setting`. Keep connection settings and account selection in the client. If the pack supports multiple accounts, include the selected account in the client cache key.

```python
from __future__ import annotations

import json
import urllib.request
from urllib.parse import quote
from typing import Any, Dict, Optional

from nexus.config import get_setting


class AcmeClient:
    def __init__(self, base_url: Optional[str] = None, token: Optional[str] = None):
        self.base_url = (base_url or get_setting("ACME_URL") or "").rstrip("/")
        self.token = token or get_setting("ACME_TOKEN")
        if not self.base_url or not self.token:
            raise ValueError("Missing ACME_URL or ACME_TOKEN")

    def get_widget(self, widget_id: str) -> Dict[str, Any]:
        req = urllib.request.Request(
            f"{self.base_url}/api/widgets/{quote(widget_id, safe='')}",
            headers={"Authorization": f"Bearer {self.token}", "Accept": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            return json.loads(resp.read().decode("utf-8"))


_default_client: Optional[AcmeClient] = None
_default_client_key: Optional[tuple[str, str]] = None


def get_client() -> AcmeClient:
    global _default_client, _default_client_key
    base_url = get_setting("ACME_URL") or ""
    token = get_setting("ACME_TOKEN") or ""
    key = (base_url, token)
    if _default_client is None or _default_client_key != key:
        _default_client = AcmeClient(base_url=base_url, token=token)
        _default_client_key = key
    return _default_client
```

## Verify the pack

1. Install the package and select its import name in `NEXUS_TOOL_PACKAGES`.
   Check the visible catalogue, aliases, page counts and full contract under
   the intended caller and profile.
2. Test `invoke_tool` with keyword arguments. For this example use
   `{"name":"acme.get_widget","arguments":{"widget_id":"W-123"}}`.
   Keep results JSON-compatible. The optional `fields` filter runs after the
   provider responds and cannot replace access controls.
3. With synthetic data, check allowed and denied cases, including a different
   account or resource when relevant. Compare HTTP and stdio with the same
   selection. Test `batch_read` and `run_scoped` only for approved reads and
   verify rejection of unsupported calls. Retain `run_code` compatibility
   where authorized. Keep observation results distinct from enforced denials.
4. Test writes with fixtures. Verify the outcome of an uncertain write before
   any retry. Never repeat a completed write or bypass a denial by switching
   caller, account or transport.
5. Run focused tests and the [repository checks](../README.md). Verify one safe,
   representative live read when the deployment is available.
