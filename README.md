# Nexus

Nexus is a Python MCP gateway with independently installable tool packs. The default branch contains the source used by the running Streamable HTTP service, including its authentication, file staging, tool discovery and execution workers.

The [gateway guide](docs/gateway.md) covers direct calls, parallel reads, scoped Python, discovery and existing Python workflows. Tool operations remain behind the gateway, so clients can discover the operations they need without loading the whole catalog.

## Run with Docker

The repository contains the core and all tool-pack sources. No sibling repositories or prebuilt overlay images are required.

```sh
cp .env.example .env
mkdir -p secrets state uploads staged-files
# Edit .env with your own token, endpoints and service credentials.
docker compose build
docker compose up -d
```

Compose binds to localhost by default. Change the published address for your own network or reverse proxy. The MCP endpoint is `/mcp`; health checks use `/healthz`. A configured bearer token is required. Store credentials in the excluded `.env` file and `secrets/` directory, never in Git.

The Docker image selects 37 active tool packs. Shared Google helpers and the retired Blackboard pack are available in the source tree; Blackboard is not enabled in the default runtime. The [October snapshot](docs/running-source.md) records the earlier baseline.

## Discover and call tools

Use `search_tools` and `get_tool` to inspect operations, or enumerate the lazy `TOOLS` catalog inside `run_code`.

```python
RESULT = load_tool("waha.get_health")()
```

Each tool pack under `tool_packs/` has its own package metadata and configuration. Install only the packs needed for a smaller deployment. The core also supports stdio through `python -m nexus.server`.

## Local installation and checks

```sh
python3.12 -m venv .venv
.venv/bin/pip install -c requirements-runtime.txt './nexus[test,scoped]' ./tool_packs/nexus_tools_*
.venv/bin/python -m nexus.selftest
env -u NEXUS_TOOL_PACKAGES PYTHONPATH="$PWD" .venv/bin/python -m pytest nexus tool_packs --import-mode=importlib
```

Run offline tests with a clean environment. The image uses the locked Python 3.12 runtime dependencies.

## Private data

Provider keys, OAuth tokens, account state, uploads and credentials are deployment data. They are excluded from Git and the Docker build context. Examples and unit tests must use synthetic values. This repository does not contain the running service's environment or mounted secret/state directories.
