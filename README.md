# Nexus

Nexus is a Python MCP gateway with independently installable tool packs. The repository includes the Streamable HTTP service, authentication, file staging, tool discovery, execution workers and a source comparison command.

The [gateway guide](docs/gateway.md) covers direct calls, parallel reads, scoped Python, discovery and existing Python workflows. Tool operations remain behind the gateway, so clients can discover the operations they need without loading the whole catalog.

## Run with Docker

Docker starts with **core only**. Choose the integrations you need with `nexus install`. Run the following from the root of a fresh checkout on a Linux or macOS host with Python 3.11+, Docker BuildKit and Compose v2.24+.

```sh
export PATH="$PWD/bin:$PATH"
umask 077
python3 -c 'import secrets; open(".env", "x").write("NEXUS_HTTP_BEARER_TOKEN=" + secrets.token_urlsafe(32) + "\n")'
mkdir -p secrets state uploads staged-files
nexus list
nexus install sonarr
```

Set `SONARR_URL` and `SONARR_API_KEY` in the private environment file to use Sonarr. The installer builds a new image and saves your selection. Use the startup command it prints. You can also install and start in one step with `nexus install sonarr --start`. Adding a pack keeps earlier selections.

- **Empty gateway**. Run `docker compose build nexus` and `docker compose up -d --wait nexus` in a fresh checkout.
- **Selected packs**. Run `nexus install sonarr radarr google_calendar`. Dependencies are included automatically.
- **Full image**. Run `nexus install --all` or `docker build --target full -t nexus:full .`.
- **Remove packs**. Run `nexus remove radarr` or `nexus remove --all` to return to core.

Compose binds to loopback by default. The authenticated MCP endpoint is `http://127.0.0.1:8000/mcp`. Check `/healthz` for liveness. Use separate client credentials and profiles in a shared deployment. See the [Docker guide](docs/docker.md) for build targets, persisted selections, upgrades and offline image tests.

## Check for upstream changes

Use the [source check guide](docs/source-updates.md) to compare installed Python registrations, OpenAPI and Google Discovery descriptions, complete MCP listings and reference files. A check produces a review report. It never installs code, updates a grant or calls a tool. Public HTTPS checks are opt-in.

```sh
nexus-sources check --config /path/to/sources.json --brief
nexus-sources status --config /path/to/sources.json
```

The [example configuration](docs/sources.example.json) lists public sources. Review each entry before enabling it. The [Nexus Packs update helper](https://github.com/Superfishintights/nexus-packs/blob/main/docs/updates.md) manages the separate Packs registry.

## Discover and call tools

After installing Sonarr, try `search_tools(query="system status", namespace="sonarr", tool_class="read", detail_level="callable", limit=5)` to get compact signatures and batch eligibility. Check `get_tool` for details before uncertain calls and writes. Prefer `invoke_tool` for one call, `batch_read` for independent approved reads and `run_scoped` for logic over selected reads. Trusted clients retain `run_code`. Use `access_status` to diagnose a block. See the [Pi extension](integrations/pi-nexus/README.md) for installation and updates.

```python
RESULT = load_tool("sonarr.get_system_status")()["version"]
```

Each tool pack under `tool_packs/` has its own package metadata and configuration. The core also supports stdio through `python -m nexus.server`.

## Optional integrations

- [Gramps Web](tool_packs/nexus_tools_gramps/README.md), [Karakeep](tool_packs/nexus_tools_karakeep/README.md) and [Starling](tool_packs/nexus_tools_starling/README.md) explain connection settings and permission boundaries.
- The [web and shopping pack](tool_packs/nexus_tools_web/README.md) needs a [separate local worker](integrations/firecrawl-local/README.md) for local reads and crawls. The gateway image does not bundle the Firecrawl executable. Local retrieval reports unavailability without the worker. Metered providers require separate explicit configuration.
- [OpenCode relay recovery](integrations/opencode-nexus/README.md) and [media result ordering](integrations/media-discovery/README.md) are optional client components. The [Packs commissioning example](integrations/improvement/README.md) runs a synthetic calculation in a separate, suggestion-only installation.

## Local development and checks

The following development setup installs all source packages for the test suite. For a local Python installation with a smaller selection, see the [distribution guide](DIST.md).

```sh
python3.12 -m venv .venv
.venv/bin/pip install -c requirements-runtime.txt './nexus[test,scoped]' ./tool_packs/nexus_tools_*
.venv/bin/python -m nexus.selftest
env -u NEXUS_TOOL_PACKAGES PYTHONPATH="$PWD" .venv/bin/python -m pytest tests nexus tool_packs --import-mode=importlib
```

Run offline tests with a clean environment. The image uses the Python 3.12 runtime constraints.

## Private data

Provider keys, OAuth tokens, account state, uploads and credentials are deployment data. They are excluded from Git and the Docker build context. Examples and unit tests must use synthetic values. This repository does not contain the running service's environment or mounted secret/state directories.
