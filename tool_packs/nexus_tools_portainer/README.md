# nexus_tools_portainer

Focused Nexus tool pack for Portainer status checks and Docker container control.

Use the pack to select a Portainer environment, inspect Docker containers and start, stop or restart a specific container. Stack and service controls are outside the supported API.

## Settings

Required:

- `PORTAINER_URL`: Base Portainer URL. The client adds `https://` when no scheme is present.

Authentication, in priority order:

- `PORTAINER_API_KEY`: Sent as `X-API-KEY`.
- `PORTAINER_JWT` or `PORTAINER_TOKEN`: Sent as `Authorization: Bearer ...`.
- `PORTAINER_USERNAME` and `PORTAINER_PASSWORD`: Used to call `/auth` and cache the returned JWT in process.

Optional:

- `PORTAINER_TIMEOUT_S`: Request timeout in seconds. Defaults to `30`.

## Use the pack

Run `nexus install portainer` from the Docker checkout. For Python installations, install this package and include `nexus_tools_portainer` in `NEXUS_TOOL_PACKAGES`.

Check server status first, then select an environment and confirm the exact container ID. Starting, stopping or restarting a container affects running workloads. Grant those operations only to clients that need them.
