# Gateway operation guide

Use Python 3.11 or newer. The HTTP image uses Python 3.12. Both transports register the same operations when installed with the same extras. Restart a long-lived client to fetch the updated MCP tool list.

| Operation | Use |
| --- | --- |
| `list_tool_namespaces` | Browse visible services and counts. |
| `search_tools` | Search by text, namespace or class. Use `compact=true` for short descriptions and page with `nextOffset`. |
| `get_tool` | Inspect arguments, examples, effect and `batchRead` before calling. |
| `invoke_tool` | Call one permitted operation with keyword arguments. This includes writes. |
| `batch_read` | Run 1 to 8 independent approved reads with up to four workers. Results follow input order. |
| `run_scoped` | Compose explicitly selected reads in a limited Python interpreter with the scoped extra installed. |
| `run_code` | Run existing Python workflows using `TOOLS`, `load_tool` and `RESULT`. |
| `list_available_tools` | Legacy stdio listing, also available over HTTP. |

## Examples

Use this object as the arguments to `invoke_tool`. The optional `fields` filter selects exact keys from a result object, each row of a list, or rows in a page. Filtering happens after the provider responds.

```json
{"name":"sonarr.get_system_status","arguments":{},"fields":["version"]}
```

Pass this to `batch_read`. A failed permission or shape check rejects the group before dispatch. Individual provider failures can occur after dispatch. Inspect each result, even when the overall success flag is false. A write with an unknown or completed outcome requires verification before any retry.

```json
{"calls":[{"name":"sonarr.get_system_status","fields":["version"]},{"name":"radarr.get_system_status","fields":["version"]}]}
```

For `run_scoped`, use a return statement. It accepts a Python subset with up to eight distinct selected tools, eight calls, four concurrent callbacks, a 16 KiB script and at most 30 seconds. Prints are discarded. A read already sent can finish within its deadline after cancellation. The gateway never retries failed scoped code in the owner interpreter.

```json
{"tools":["sonarr.get_system_status"],"code":"return (await call_tool('sonarr.get_system_status', {}))['version']"}
```

## Deployment controls

- The image caches catalog metadata until restart or a pack selection change. Set `NEXUS_CATALOG_IMMUTABLE=0` for editable code. Source installs refresh by default. Authorization remains request-specific.
- Restricted grants intersect namespaces, tool names and classes. Denials take precedence. Broad grants skip unreviewed inferred effects. Check restricted profiles before rollout. Unrestricted Python remains a trusted owner capability. Keep its credentials private.
- `NEXUS_BATCH_READ_TOOLS` replaces the reviewed defaults with a comma-separated list. An entry must still have a declared or reviewed read effect and pass caller policy. Use a nonmatching name such as `none` to disable all.
- Provider reuse requires an approved read and an exact entry in `NEXUS_POOLED_READ_TOOLS`. The image selects six status and schema reads. Other installations start with reuse off. Use `NEXUS_PROVIDER_POOL_SIZE=0` to disable it. Defaults are four processes, 100 requests per worker and 120 idle seconds. Operations with account selectors and writes use isolated processes. Calls over the shared Python snippet channel serialize. Use a batch for independent parallel reads.
- Install `./nexus[scoped]` for Monty. The stdio print handler depends on a FastMCP implementation detail. The gateway registers the operation only with the tested FastMCP and Monty versions. Retest both transports when upgrading.
- Configure `CHAT_HISTORY_DEFAULT_CONTACT` to enable omitted-contact lookups. Existing Playtomic notifications require `PLAYTOMIC_NTFY_TOPIC`. Optional shortened links require `PADDY_LINKS_PUBLIC_HOST` along with the API URL and key file. Keep these values outside Git.
