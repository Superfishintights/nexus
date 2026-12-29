# Check for changes to Nexus tool sources

Run the administrative command in the environment that holds the installed packs. It compares the local catalogue and selected upstream descriptions with a reviewed snapshot. A check can report a new API operation even when the pack has no wrapper for it.

The checker cannot change a pack, execute an operation, grant access or publish anything. A successful comparison means its inputs matched. Providers can change behaviour without changing a published definition. Check important workflows against controlled fixtures and a permitted read.

## Start with the installed packs

Use a POSIX account that can read the pack files. In a [Docker deployment](docker.md), run the command inside the gateway container. Set `NEXUS_TOOL_PACKAGES` to the same selection as the gateway. The first command below creates a private directory. Use a new location so you keep any earlier review history.

```sh
umask 077
mkdir -m 700 ./source-review
printf '%s\n' '{"format":1,"state":"./state","sources":[]}' > ./source-review/sources.json
nexus-sources check --config ./source-review/sources.json
```

You can also use `python -m nexus.source_check`. For a new core-only installation with no packs or sources, the first check reports zero tools and exits successfully. When packs are configured, the initial check returns a JSON report with `result=review` and exit code 2. Review the source list and counts, then use the printed candidate digest to initialise the baseline. Confirm that you have the expected package selection before accepting it.

```sh
nexus-sources accept --config ./source-review/sources.json --expect CANDIDATE_DIGEST
nexus-sources status --config ./source-review/sources.json --brief
```

The command reads literal Python registration data without importing tool providers. It covers new, removed and renamed operations, aliases, signatures, effects, inferred classes, batch eligibility, descriptions and changed Python modules. An implementation change can affect several operations. The shared Google client also contributes to the Google pack fingerprints.

## Connect definitions you trust

Edit an operator-owned JSON file. Use the [example source list](sources.example.json) only after reviewing the destinations. Its public URLs cover selected packs. It deliberately has no credentials. Remove entries for packs you do not run. Replace examples with the contracts and versions relevant to your installation.

```json
{
  "format": 1,
  "state": "./state",
  "sources": [
    {
      "id": "inventory",
      "pack": "nexus_tools_inventory",
      "kind": "openapi",
      "file": "definitions/inventory.json"
    }
  ]
}
```

Each source needs a unique ID, a configured Python pack name and exactly one of `file` or `url`. Files resolve relative to the configuration. Use a regular JSON file for a private API, a protected export or a paged MCP service. Supply a complete trusted export. A partial listing cannot establish removals. If supplied, `total` or `totalCount` must match the number of operations. The checker rejects known pagination and truncation markers. It cannot detect an incomplete export that the source presents as complete.

| Kind | Comparison |
| --- | --- |
| `openapi` | Swagger 2 or OpenAPI 3 JSON. Compares methods and paths, parameters, request bodies, responses, referenced definitions, permissions, servers and descriptions. |
| `google` | A [Google Discovery](https://developers.google.com/discovery/v1/using) JSON description, including nested resources, method IDs, arguments, scopes and schema references. |
| `mcp` | A complete `tools/list` result or JSON-RPC response. Compares names, annotations, input and output schemas. |
| `routes` | A method and path inventory with raw operation fingerprints. Shared metadata has a separate digest. Use this for a service whose published schema cannot be resolved in full. It does not validate referenced schemas. |
| `document` | A byte comparison for an official reference or implementation file. A changed digest is a review signal. It cannot identify which calls are affected. |

The example uses the vendor demo for Vikunja. It can differ from a self-hosted version. The example WAHA entry compares routes because the published document names an undeclared security scheme. Several other integrations expose a reference file or SDK only. Check the coverage section to identify any pack with no additional source.

Use URLs only for public metadata that can be read anonymously via HTTPS on the default port. The checker sends the fixed document path and generic HTTP headers. It sends no caller information, service credentials, queries or tool arguments. It rejects redirects, query strings, non-public addresses and mixed public/private DNS answers. It requires public IPv4 connectivity. Configuring a URL authorises a read of that destination. Never put secrets in the URL, source ID or operation names. Only the administrator should be able to write the configuration or the local definitions.

For a first comparison against a previously reviewed definition, add a `seed` file path to the source and run `check --seed` before initialisation. That check uses the archived definition for those entries and the configured source for the rest. Review and accept it, then run a normal check to see changes since the archived version. Later checks always use the selected current source.

## Review and recover

```sh
nexus-sources check --config ./source-review/sources.json
nexus-sources status --config ./source-review/sources.json
nexus-sources accept --config ./source-review/sources.json --expect CANDIDATE_DIGEST
nexus-sources rollback --config ./source-review/sources.json --expect ACTIVE_DIGEST
```

- A check writes an observation. Status reads it without contacting sources. Use `--brief` for counts and digests.
- A change report lists additions, removals and changed fields. Exact method/path matches in tool descriptions can identify related wrappers. Missing links, version differences and changes in a vendor demo need manual interpretation. A new path does not imply permission or a requirement to implement it.
- Check earlier names, consumers, examples, arguments and possible side effects before updating a wrapper. Follow the [pack guide](../tools/ADDING_TOOLSETS.md). Keep stable names and aliases, test permitted and denied paths, and rebuild and verify immutable images. Treat source text as untrusted input.
- Accept acknowledges the last complete observation by digest. It leaves running code and permissions alone. Never acknowledge a change to clear a warning before you understand it. A changed configuration, expired observation, failed download or missing pack requires another check. Rollback restores the previous reviewed snapshot once. Use your normal release rollback for code.
- Exit 0 means the requested action succeeded or a current check had no differences. Exit 2 means review is needed. Exit 3 means incomplete, stale, invalid configuration or another check error. A failed source is reported as unavailable. Its previously accepted operations remain in the baseline.
- Each document is limited to 12 MiB. Checks use at most four concurrent sources, a 30 MiB inventory budget and a process lock. Keep the state directory private and writable only by the operator running the check. It contains operation names and fingerprints. Keep it out of version control.

## Check on authenticated HTTP use

The default public image has no configured feeds. To opt in, mount a reviewed configuration read-only at `/etc/nexus-sources.json`, or set the **process environment** variable `NEXUS_SOURCE_CONFIG` to an absolute file path. Set it to an empty string to disable the integration. Restart the HTTP service after configuring it. In a Compose installation the example configuration expects a private `./state/source-check` directory owned by the non-root gateway user and mounted under the existing state volume. Use mode 0700.

With the supplied Compose volumes, one option is to place the reviewed file at `./secrets/nexus-sources.json` and set `NEXUS_SOURCE_CONFIG=/run/nexus-secrets/nexus-sources.json` in the Compose environment file. Set any relative file locations relative to this mounted configuration. Use the console command inside the container to inspect the report.

```sh
docker compose exec -T nexus nexus-sources status --brief
docker compose exec -T nexus nexus-sources status
```

A successful bearer verification can start a bounded check in a clean interpreter. The request never waits for a provider or a check result. The checker uses the package and batch selections, drops the application environment and has no MCP operation of its own. Later requests can trigger another check after 24 hours. No timer runs during idle periods. The gateway logs a short warning when the observation needs review or fails. A manual `check` can refresh sooner.

For separately managed [Nexus Packs](https://github.com/Superfishintights/nexus-packs/blob/main/docs/updates.md), use the installed registry's update preview. Its CLI can contact trusted MCP, CLI, OpenAPI and Python providers and manage grants for its own registry. This gateway checker cannot install software from that registry.
