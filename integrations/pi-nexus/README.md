# Pi extension for Nexus

Install once per interactive Pi agent directory. Each new session discovers the extension from its global extensions folder, regardless of the working directory. The extension uses Streamable HTTP and never launches a local Python gateway.

## Install and update

Use Pi with Node 22.13 or newer, npm and a Linux shell with coreutils and flock. Run as the user who owns the Pi profile. From this directory, run:

```sh
./install.sh
```

The installer checks the locked dependencies and runs local fixtures before linking the release. To replace an older directory at `~/.pi/agent/extensions/nexus-mcp`, inspect it and use `./install.sh --replace-existing`. The installer saves the old directory outside Pi's extension search path. It does not edit Pi's model, account, tool filters or session history. Keep only one registration. Remove any separate generic MCP registration for the same Nexus account before using this extension.

After a source update, run `./install.sh` again. An unchanged release keeps its link. Existing sessions need `/reload` or a fresh process to load new code. Use `./install.sh --rollback` and reload to restore the previous extension. Keep the previous release's compatible credentials available during a migration. Rolling back code does not reactivate a revoked token.

## Configure the connection

Provision credentials separately from the extension. Use a private directory under `$XDG_CONFIG_HOME/nexus`, which defaults to `~/.config/nexus`, with these files:

| File | Contents |
| --- | --- |
| `pi-http-url` | Full HTTPS gateway URL ending in `/mcp`. Plain HTTP is accepted only on loopback. |
| `pi-http-token` | The token assigned to this Pi client. Keep mode 0600. |
| `ca.pem` | Optional private CA certificate. If your certificate uses an older filename, set `PI_NEXUS_MCP_CA_FILE` to its full path before upgrading. Standard public certificates use the system defaults. |
| `pi-legacy-list` | Optional. Use `individual` for clients whose older listing returned all names. The default is a namespace summary. |

Use `PI_NEXUS_MCP_URL` with `PI_NEXUS_MCP_TOKEN_FILE` to select a different connection. `PI_NEXUS_MCP_CA_FILE` selects a certificate. A Pi-specific token file takes priority over `PI_NEXUS_MCP_TOKEN`. Legacy `NEXUS_HTTP_BEARER_TOKEN` and `NEXUS_HTTP_TOKEN` apply only to an unprovisioned default agent directory with an explicit URL. A missing or invalid provisioned token never falls back to a shared token.

For a separate interactive agent directory, set `PI_CODING_AGENT_DIR` when installing and launching. Give that profile an explicit URL, Pi credential and any required CA file. Never copy owner credentials into a service account. Embedded SDK sessions with their own tools or disabled extensions remain separate.

## Use and troubleshoot

- `/nexus-mcp-status` lists the advertised operations and reports caller, profile and mode when supported. `/nexus-mcp-reconnect` rereads configuration and reconnects. Use `/reload` to expose newly added operations.
- `nexus_list_tool_namespaces` lists services. `nexus_list_available_tools` keeps the previous listing convention. Pass `individual=true` for individual names or `false` for the namespace summary.
- Start with `nexus_search_tools`. For a read, try `detail_level="callable"`, `limit=5`, `tool_class="read"` and a known `namespace`. Check the returned signature. Use `nexus_get_tool` for writes, `classInferred=true`, missing eligibility or unclear effects. Use `compact=true` for shorter listings and pass `nextOffset` as the next `offset`.
- Use `nexus_invoke_tool` for one permitted operation. Use `nexus_batch_read` for up to eight independent reads with `batchRead=true`. Inspect every result. Use `nexus_run_scoped` for logic over selected approved reads. Existing trusted Python workflows can use `nexus_run_code`.
- Check `nexus_access_status` with an optional `operation` and `arguments` when advertised. A decision in observation mode records a proposed restriction. A denial ends the attempt. Keep the reason and reference private to the operator. Verify the outcome of an uncertain write before any retry.

## Verify

`npm ci --ignore-scripts && npm test` runs loopback tests with synthetic credentials. To verify an installed interactive profile with Chaptarr access, run `node test/pi-smoke.mjs`. This optional check uses the actual Pi extension loader, signed-in gateway and read-only contracts. It does not invoke a model. Set `PI_NEXUS_SDK` to the Pi SDK package directory if Pi is outside npm's global module root.
