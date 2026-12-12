# nexus-core

Core runtime package for the Nexus MCP server.

This package contains:

- MCP server/runtime code under `nexus/`
- lazy tool discovery and policy enforcement
- runner and execution worker support

## Execution boundary

Phase 1 keeps the host/runner contract explicit:

- `server.py` is the host boundary. It owns MCP entrypoints, tool discovery,
  active policy resolution, and the decision to execute model-authored code.
- `runner.py` builds the execution globals for snippets (`RESULT`,
  `RUNNER_SETTINGS`, `TOOLS`, `load_tool`) and reuses a pooled persistent execution
  worker by default.
- `execution_worker.py` is the bounded subprocess entrypoint for snippet
  execution and can process multiple requests before restart.
- `tool_catalog.py`, `tool_registry.py`, and `tool_policy.py` stay on the host
  side of the boundary so approved tool access continues to flow through Nexus
  policy checks instead of direct runner imports.

In restricted mode, snippets lose `__import__`, only canonical allowed tools can
be loaded, and approved tool calls still succeed through `load_tool(...)` while
still counting against the snippet timeout budget. Those approved tool calls now
use isolated subprocesses by default. Operators can reuse workers for selected reads. Queue wait time counts
against the same request deadline.

Restricted mode is not a full hostile-code sandbox. It blocks direct imports and
common introspection/frame escapes, but untrusted-code isolation still requires
an OS/container boundary outside the Python runtime itself.

Tool integrations are distributed separately as installable tool-pack packages such as:

- `nexus-tools-jira`
- `nexus-tools-n8n`
- `nexus-tools-sonarr`
- `nexus-tools-radarr`
- `nexus-tools-tautulli`
- `nexus-tools-starling`

Configure installed tool packs with `NEXUS_TOOL_PACKAGES`, for example:

```bash
export NEXUS_TOOL_PACKAGES="nexus_tools_jira,nexus_tools_n8n"
```

For full monorepo documentation, see the repository root `README.md`.

## Discover tools by service and operation class

Within `run_code`, start with the policy-visible namespace inventory:

```python
RESULT = TOOLS.namespaces()
```

Each item includes `namespace`, `toolCount`, and counts by catalog class in
`classes`. Inventory and search inspect metadata without importing or calling
provider tools. A namespace count does not prove provider health or access.

Use exact filters when you know the service and the type of operation:

```python
RESULT = TOOLS.search_page(
    "messages", namespace="waha", tool_class="read", limit=5
)
```

The result includes `tools`, `totalMatches`, `returnedCount`, `offset`, `limit`,
`hasMore`, and `nextOffset`. `totalMatches` counts all matching visible tools
before pagination. When `nextOffset` is not `None`, repeat the same query and
filters with that offset. Empty or whitespace-only queries browse the namespace
in name order. An unknown namespace returns an empty page. `namespace=""`
selects tools without a namespace. Page limits must be positive integers and
offsets must be nonnegative integers.

```python
# Get a bounded page of Chaptarr contracts without dumping the entire catalog.
page = TOOLS.search_page(namespace="chaptarr", tool_class="read", limit=10)
RESULT = {
    "names": [tool["name"] for tool in page["tools"]],
    "total": page["totalMatches"],
    "nextOffset": page["nextOffset"],
}
```

`TOOLS.search(query, limit, detail_level)` still returns a list. It also accepts
keyword-only `namespace`, `tool_class`, and `offset`. Class filters use the
catalog's existing `read`, `write`, `destructive`, or `admin` classification.
They narrow discovery; they do not change execution permissions or independently
verify a provider's behavior. Inspect `TOOLS.get_tool(name)` before invocation.

MCP clients can use `search_tools` directly. It accepts the same filters and
offset and returns the same page
fields, plus `success` and the active `policy`. Its `totalMatches` now means the
full matching count; use `returnedCount` for the size of this page. The deployed
namespace-list endpoint and its provider descriptions are unchanged.

Every page inside one `run_code` call uses the same catalog snapshot. Separate
MCP search calls refresh the catalog, so their results can change if tools are
installed or the policy changes between requests. These capabilities belong to
the Python runtime; the TypeScript runtime is unchanged.


## Phase-1 benchmark harness

Run `python -m nexus.benchmark_phase1` to capture a JSON baseline under `.omx/benchmarks/`.
The harness measures catalog search, canonical tool lookup, trivial `run_code`, and lazy `TOOLS.search(...)` execution so later runtime changes can be compared against a stored control.

Use `NEXUS_RUN_CODE_MODE=oneshot` to force the legacy spawn-per-call path when benchmarking or debugging.

Persistent-runner tuning knobs:

- `NEXUS_RUN_CODE_MODE=persistent_pool` (default)
- `NEXUS_RUN_CODE_MODE=persistent` for a single warm worker
- `NEXUS_RUN_CODE_MODE=oneshot` for the legacy spawn-per-call path
- `NEXUS_PERSISTENT_WORKER_POOL_SIZE` (default `4`)
- `NEXUS_PERSISTENT_WORKER_MAX_REQUESTS` (default `100`)
- `NEXUS_PERSISTENT_WORKER_IDLE_SECONDS` (default `300`)

For stdlib-only verification and on-demand comparison runs:

```bash
python nexus/selftest.py --benchmark
python nexus/selftest.py --compare-run-modes
```
