# Install Nexus packs with Docker

The default Docker and Compose builds install the gateway with no integration packs. Authentication, permissions, discovery, execution, scoped reads and the source checker are included. An empty result from tool discovery is expected until you select a pack.

## Start from a checkout

Use Docker with BuildKit, Docker Compose v2.24 or later and Python 3.11 or later on a Linux or macOS host. Run these commands from the repository root. The checkout launcher uses only the Python standard library. It also works as `./bin/nexus` without changing your path.

```sh
export PATH="$PWD/bin:$PATH"
nexus list
umask 077
python3 -c 'import secrets; open(".env", "x").write("NEXUS_HTTP_BEARER_TOKEN=" + secrets.token_urlsafe(32) + "\n")'
mkdir -p secrets state uploads staged-files
```

The setup command creates a new private environment file and refuses to overwrite an existing one. If you already have one, keep it and confirm your HTTP access settings. Give clients their own credentials and access profiles for shared deployments. Keep all keys out of Git and image builds.

For the empty gateway, run `docker compose build nexus` followed by `docker compose up -d --wait nexus`. You can skip that step and install your first pack immediately.

## Add and remove integrations

```sh
nexus install sonarr
nexus install radarr google_calendar
nexus list
nexus remove radarr
```

Each successful command builds a replacement image and saves the selection. Adding packs keeps earlier selections. Installing an existing pack rebuilds it from the current checkout. A failed build leaves the saved selection in place. A build alone leaves the running service alone.

Use the startup command printed after a build, or add `--start` to apply the new image immediately. Startup can replace the Nexus container and interrupt active requests. The command waits for Compose health and affects only the Nexus service. For example, after configuring `SONARR_URL` and `SONARR_API_KEY` in your local environment file, run the following.

```sh
nexus install sonarr --start
curl --fail http://127.0.0.1:8000/healthz
```

The bearer-protected MCP endpoint is `http://127.0.0.1:8000/mcp`. Set `NEXUS_PUBLISH_PORT` to change the host port. Keep the service on loopback or use a trusted TLS reverse proxy. Check access with `access_status` before calling any provider. A healthy gateway can have missing provider credentials. Configure and check the individual service separately.

For the full catalogue, or to return to an empty gateway, use the following commands individually.

```sh
nexus install --all
nexus remove --all
```

The full build selects 40 active packs and installs the shared Google helper. This release exposes 41 namespaces, 2,310 discoverable operations and 66 compatibility aliases before caller restrictions. The retired Blackboard pack stays out of all builds.

## What gets installed

- The installer accepts exact names from `nexus list`. It builds local packages under `tool_packs/` with the runtime constraints. The runtime image contains the installed wheels' contents and dependencies. Other pack sources stay outside its layers.
- Each Google pack adds `nexus_tools_google_common` as a library. Only Vaultwarden adds Node.js and the Bitwarden CLI. Use a writable private configuration directory for that CLI.
- The [web pack](../tool_packs/nexus_tools_web/README.md) includes shopping. Local retrieval requires its [separate worker](../integrations/firecrawl-local/README.md). Some integrations require additional services, mounts or user-supplied programs. See the [Starling signer](../tool_packs/nexus_tools_starling/README.md) and the individual pack guides.
- Pack installation does not configure accounts or edit access profiles. Existing policies still apply. Review any broad namespace or unrestricted grants before adding operations. Removing a pack leaves credentials and mounted data in place.
- Use [source checks](source-updates.md) for changes to installed packs and reviewed upstream definitions. To apply updated code, review the checkout changes, rebuild and test. Keep the previous image ID and selection for rollback.

## How Compose retains the selection

The CLI creates a local `compose.override.yaml` after a successful build. This file records the target, image tag and exact pack list. Git ignores it. Compose uses it on later starts and rebuilds. The generated runtime selection takes precedence over old `NEXUS_TOOL_PACKAGES` entries in the service environment file. Check `nexus list` for the saved selection. It can differ from a still-running image until you start the replacement.

The CLI preserves custom overrides and refuses to replace them. Use the explicit Docker targets below if you manage your own Compose files. If you set `COMPOSE_FILE` in an environment file, use `--start` or the printed command with both `-f` options. An explicit `docker compose -f compose.yaml` by itself selects core only. The build needs package registry access. If your BuildKit environment requires the host network for DNS, set `NEXUS_BUILD_NETWORK=host` for the build on a trusted host.

## Upgrade an existing installation

Keep a copy of the current image ID, Compose configuration and private state. Select the packs your clients need before rebuilding. A fresh checkout builds an empty gateway until you make that selection. For the complete supported set, run `nexus install --all`.

- If you already use a Playtomic venue registry, mount your own file and set `PLAYTOMIC_VENUE_REGISTRY`. New images have an empty list. See the [registry example](../tool_packs/nexus_tools_playtomic/README.md).
- For WAHA owner tools, follow the [explicit sender configuration](../tool_packs/nexus_tools_waha/README.md) before upgrading. Keep the same sender, ledger and pending identifiers. Do not replay submissions.
- The [Pi extension](../integrations/pi-nexus/README.md) accepts an explicit certificate path with `PI_NEXUS_MCP_CA_FILE`. Use it if your existing certificate uses a different filename.

## Explicit Docker targets

```sh
docker build -t nexus:core .
docker build --target selected --build-arg NEXUS_PACKS=nexus_tools_sonarr,nexus_tools_google_calendar -t nexus:media .
docker build --target selected-vault --build-arg NEXUS_PACKS=nexus_tools_vaultwarden -t nexus:vault .
docker build --target full -t nexus:full .
```

The build argument takes comma-separated Python module names. Use `selected-vault` whenever the selection contains Vaultwarden. The CLI handles target selection for you. Changing a runtime environment variable alone cannot install a missing package.

## Check local images offline

Run these checks against the four tags above. Each check starts a disposable, read-only container with a synthetic bearer token, no external network and no host data. It checks the installed distributions and resources, loads each registration, verifies authentication, exercises the HTTP gateway and removes the test container. The full example also reads the packaged Chaptarr schema.

```sh
scripts/check_docker_image.sh nexus:core
scripts/check_docker_image.sh nexus:media sonarr google_calendar
scripts/check_docker_image.sh nexus:vault vaultwarden
scripts/check_docker_image.sh nexus:full --all
```
