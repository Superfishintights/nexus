# Gateway operation guide

Use Python 3.11 or newer. The HTTP image uses Python 3.12. Both transports register the same operations when installed with the same extras. Restart a long-lived client to fetch the updated MCP tool list.

| Operation | Use |
| --- | --- |
| `list_tool_namespaces` | Browse visible services and counts. |
| `search_tools` | Search by text, namespace or class. Use `detail_level="callable"` for signatures and batch eligibility, or `compact=true` for a short list. |
| `get_tool` | Check the full contract before writes, for inferred effects or when the action is unclear. |
| `access_status` | Check caller, profile and a proposed operation without dispatch. |
| `invoke_tool` | Call one permitted operation with keyword arguments. This includes writes. |
| `batch_read` | Run 1 to 8 independent approved reads with up to four workers. Results follow input order. |
| `run_scoped` | Compose explicitly selected reads in a limited Python interpreter with the scoped extra installed. |
| `run_code` | Run existing Python workflows using `TOOLS`, `load_tool` and `RESULT`. |
| `list_available_tools` | Legacy stdio listing, also available over HTTP. |

## Find a read

Pass a short description of the task. Add the exact namespace when you know it.

```json
{"query":"system status","namespace":"sonarr","tool_class":"read","detail_level":"callable","limit":5}
```

Check the name, effect and signature. An explicit read can go straight to `invoke_tool` when the client permits it. If `classInferred` is true, inspect the full definition and verify the effect. Use only approved `batchRead=true` operations for batching and scoped code. Discovery never grants permission.

The default summary includes the signature and batch eligibility. The callable view omits internal module and loading details. On an older server, check for the actual `batchRead` field before relying on a callable result. An older server can echo an unfamiliar detail level.

To fetch more matches, pass `nextOffset` as `offset` with the same query and filters. Mirrored operations can appear on later pages. An empty query lists names in lexical order. Restart paging if the catalogue or grants change.

## Call and check the result

Use this object as the arguments to `invoke_tool`. The optional `fields` filter selects exact keys from a result object, each row of a list, or rows in a page. Filtering happens after the provider responds.

```json
{"name":"sonarr.get_system_status","arguments":{},"fields":["version"]}
```

For a page with a `rows` array and a `next` cursor, `fields=["id","next"]` keeps row IDs and the cursor together. Check `omittedPageFields` and `omittedOutcomeFields` before inferring completeness. They identify common omitted keys without returning their values. Inspect the original receipt for unfamiliar formats. A successful gateway call can still carry a provider error. Check `providerFailure` and the returned fields.

After a timeout, the provider might still be working. An unknown outcome does not mean no results. Reconcile a change at its source before deciding what to do next. Never repeat a completed or uncertain write. A Sonarr season search can expand into sequential episode lookups. Limiting the returned results does not bound that scan. Report the incomplete search and check progress before considering a narrower lookup.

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
- Provider reuse requires an approved read and an exact entry in `NEXUS_POOLED_READ_TOOLS`. The opt-in full image selects six status and schema reads. Other installations start with reuse off. Use `NEXUS_PROVIDER_POOL_SIZE=0` to disable it. Defaults are four processes, 100 requests per worker and 120 idle seconds. Operations with account selectors and writes use isolated processes. Calls over the shared Python snippet channel serialize. Use a batch for independent parallel reads.
- Install `./nexus[scoped]` for Monty. The stdio print handler depends on a FastMCP implementation detail. The tested FastMCP and MCP pairs are 4.2.8 with 2.3.0 and 4.2.12 with 2.4.1. The split packages must match and all Monty packages must be 1.7.0. Other combinations omit `run_scoped`. Retest both transports when upgrading.
- Configure `CHAT_HISTORY_DEFAULT_CONTACT` to enable omitted-contact lookups. Existing Playtomic notifications require `PLAYTOMIC_NTFY_TOPIC`. Optional shortened links require `PADDY_LINKS_PUBLIC_HOST` along with the API URL and key file. Keep these values outside Git.

## Client access over HTTP

Use the shared HTTPS endpoint for interactive clients that can reach it. Verify its certificate and issue a different random bearer token to each installation. Keep stdio for local environments and clients with their own pack selection or credentials. A dedicated service or broker must keep its existing identity. Never switch identities, transports or interpreters to work around a denial.

Set `NEXUS_ACCESS_FILE` to the absolute path of a private JSON file, for example `/run/nexus-secrets/access.json`. Mount its parent directory read-only. Set `NEXUS_ACCESS_DB` to a writable private path such as `/run/nexus-state/access/events.sqlite3`. Use a directory with mode 0700 owned by the gateway user. These settings work in Compose through the existing environment file. Keep the registry and original tokens out of version control.

The following example uses placeholders. Generate a separate high-entropy token for each client. Put the lowercase SHA-256 digest of the token without a trailing newline in the registry. Deliver the original only to the assigned client. Legacy environment bearers retain server-wide privileges. Remove each old bearer and restart the service after its last consumer has migrated.

```json
{
  "profiles": {
    "owner": {"python": true, "files": true},
    "media": {"allow_namespaces": ["sonarr", "radarr"], "allow_classes": ["read"]},
    "alerts": {
      "allow_tools": ["waha.get_health", "waha.send_text"],
      "constraints": {"waha.send_text": {"session": ["default"], "chat_id": ["example"]}}
    }
  },
  "clients": {
    "editor": {"profile": "owner", "mode": "enforce", "sha256": "<editor digest>"},
    "monitor": {"profile": "media", "mode": "enforce", "sha256": "<monitor digest>"},
    "notifier": {"profile": "alerts", "mode": "enforce", "sha256": "<notifier digest>"}
  }
}
```

- `enforce` checks canonical operations in discovery and at dispatch. Only a trusted profile with `python: true` can run arbitrary Python. It cannot have operation restrictions. A restricted client can still use eligible direct, batch and scoped calls. File staging is a separate grant. The server's own policy remains in force.
- A restricted profile starts with no operations. Combine `allow_tools`, `allow_namespaces` and `allow_classes` to narrow access. An exact tool grant can cover a legacy operation. A namespace or class grant requires a declared or reviewed effect. A broad profile can instead use `allow_all: true`, which includes unreviewed and future operations. Exclude operations with `deny_tools`, `deny_namespaces` or `deny_classes`. Denials take precedence. This does not confer batch eligibility.
- Constraints use canonical operation names and exact top-level arguments. Each listed argument must be present with an allowed value and type. Check the current operation signature. This cannot constrain what a generic script, proxy or unrestricted Python process can do. Give genuinely isolated clients a separate service with only the credentials they need.
- Use `observe` only for already trusted clients. It retains the earlier server access, including Python and file staging where available. Review predicted blocks before changing a client to `enforce`. Never give an untrusted client an observation token.
- Validate the candidate registry in the gateway environment with `NEXUS_ACCESS_FILE=/absolute/path/to/candidate.json python -c 'from nexus.access import clients; print(len(clients()))'`. Replace the live file atomically. Changes apply to subsequent requests, including initialized sessions. Invalid configuration can block authentication. Keep a validated previous copy. Set one client to `disabled` or replace its digest to revoke that token. For rollback restore the affected client's previous rules and verify its identity with a safe call. An in-flight action can still complete.

### Diagnose a block

Call `access_status` without arguments to identify the caller. Supply the intended canonical `operation` and relevant keyword `arguments` to check a proposed call without contacting the provider or spending an approval. Use `run_code` or `files` to check those capabilities. The result describes the caller, profile, mode, decision, reason and reference. A decision of `observe` predicts a block. Respect `deny`. Check batch eligibility separately with `get_tool`. A permitted call can still fail in the provider.

Run `python -m nexus.access_log history --problems --caller monitor` in the gateway environment. The optional local history stores labels, reason codes, durations and outcomes. It omits arguments, Python source, responses and tokens. It retains up to 20,000 events and periodically removes entries older than 14 days. A history failure does not retry or mask a completed action. Review proxy and client logs separately.

Only add `approval_tools` to an enforced profile for operations that need a separate one-use approval. Keep existing broker approval flows. To authorize one exact operation, pass its JSON keyword arguments on stdin to `python -m nexus.access_log grant --caller notifier --profile alerts --operation waha.send_text --ttl 120`. The default lifetime is 120 seconds and the maximum is 600. The database stores a digest. A check can become stale. Dispatch spends the approval atomically before contacting the provider. A failed dispatch can spend it too. Use `python -m nexus.access_log revoke --caller notifier` to clear outstanding grants. Verify any uncertain write before taking further action.


## Source maintenance

Use the [operator source checker](source-updates.md) to inspect new and changed operations outside the agent session. It cannot alter the serving catalogue. Review provider changes in a disposable environment before deploying a new image. Keep named credentials, role profiles and any required approval rules intact.

Field projection recognises the named row collections `bookmarks` and `pages` as well as `items`, `records`, `rows` and `results`. Request row fields and any continuation keys together. For example, `fields=["id","nextCursor"]` selects IDs inside a bookmark page and retains its cursor. Requesting the entire collection name explicitly returns whole rows. Inspect any omission or provider failure indicators.
