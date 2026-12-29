# Nexus

Nexus is an MCP gateway for tools you host yourself. Give a client one endpoint, select the integrations you need and control what each client can do. The default Docker image starts with **no integration packs**.

For packaged integrations such as Sonarr, Google Calendar and Home Assistant, use this repository. To turn an API, CLI, Python library or another MCP server into a tool registry, see [Nexus Packs](https://github.com/Superfishintights/nexus-packs).

## Start with Docker

Use Docker with BuildKit, Compose v2.24+ and Python 3.11+ on Linux or macOS. Run the commands below from the repository root in a fresh checkout.

### 1. Set up the gateway

```sh
export PATH="$PWD/bin:$PATH"
umask 077
python3 -c 'import secrets; open(".env", "x").write("NEXUS_HTTP_BEARER_TOKEN=" + secrets.token_urlsafe(32) + "\n")'
mkdir -p secrets state uploads staged-files
nexus list
```

This creates a private `.env` file with a random access token. If you already have one, keep it and skip the Python command. The `PATH` setting lasts for the current shell. You can always use `./bin/nexus` instead.

### 2. Choose your tools

For example, add `SONARR_URL` and `SONARR_API_KEY` to `.env` using your own values. Use a URL reachable from inside the container. Install the pack and start Nexus.

```sh
nexus install sonarr --start
```

To try the empty gateway first, run `docker compose up -d --build --wait nexus` in a fresh checkout. No provider account is needed.

### 3. Check the connection

```sh
curl --fail http://127.0.0.1:8000/healthz
```

Expect `{"status":"ok"}`. Connect your MCP client using Streamable HTTP at `http://127.0.0.1:8000/mcp`. Use the token from `.env` as the bearer credential. Keep it out of prompts, logs and Git. The health check confirms the gateway is running. To check Sonarr, ask the connected client to read the Sonarr version.

## Manage packs

| Command | What it does |
| --- | --- |
| `nexus list` | Shows available packs and the saved selection. |
| `nexus install sonarr` | Builds an image with Sonarr and keeps your other selections. |
| `nexus install radarr google_calendar` | Adds both integrations and the shared Google library. |
| `nexus remove radarr` | Rebuilds without Radarr. |
| `nexus install --all` | Builds the complete active catalogue. |
| `nexus remove --all` | Returns to core only. |

By default, a successful build saves the selection and prints the command to start the new image. Add `--start` to replace the running Nexus service immediately. This can interrupt active requests. A failed build preserves the saved selection. Credentials and access profiles stay under your control.

## Next steps

- [Docker and Compose](docs/docker.md) covers dependencies, rebuilding, existing installations, network settings and image checks.
- [Gateway and permissions](docs/gateway.md) explains discovery, individual calls, batches, scoped Python and separate client identities. Review grants before exposing new integrations. Keep the default loopback binding or use TLS for remote access.
- [Source updates](docs/source-updates.md) explains how to check installed code and opt into comparisons with upstream definitions. The checker flags changes for review and cannot install code or grant access.
- [Pack directory](tool_packs/) contains integration-specific setup. The [web and shopping pack](tool_packs/nexus_tools_web/README.md) uses a [separate worker](integrations/firecrawl-local/README.md) for local retrieval.
- [Local Python](DIST.md) covers installations without Docker. The [core bundle](BUNDLE.md) contains the runtime files. See the [pack authoring guide](tools/ADDING_TOOLSETS.md) to add an integration.
