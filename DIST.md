# Distribution guide

Install selected Docker integrations from a source checkout with `nexus install sonarr`. The [Docker guide](docs/docker.md) covers prerequisites, multiple packs, dependencies and the full build. The commands here cover local Python installations.

## Local Python packages

Core provides the gateway and workers. The repository contains independent Python projects under `tool_packs/`. Install the ones you need in the same environment as core. Use Python 3.12 for the published constraints.

```sh
python3.12 -m venv .venv
.venv/bin/pip install -c requirements-runtime.txt './nexus[scoped]' ./tool_packs/nexus_tools_sonarr
export NEXUS_TOOL_PACKAGES=nexus_tools_sonarr
.venv/bin/python -m nexus.selftest
```

For Google integrations, install the shared helper in the same transaction.

```sh
.venv/bin/pip install -c requirements-runtime.txt ./tool_packs/nexus_tools_google_common ./tool_packs/nexus_tools_google_calendar
export NEXUS_TOOL_PACKAGES=nexus_tools_sonarr,nexus_tools_google_calendar
.venv/bin/python -m nexus.selftest
```

Configure credentials and permitted calls before connecting real services. The setting selects installed Python import roots. Leave it unset for an empty core. Explicitly add each integration you intend to use and omit the shared Google library. The separate [Nexus Packs project](https://github.com/Superfishintights/nexus-packs) uses its own registry and `nexus-packs` command.

## Core bundle

The [single-file bundle](BUNDLE.md) contains the core runtime files. It has no pack sources. The Docker installation command needs a complete source checkout on the host.
