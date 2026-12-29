# Sonarr connector

The connector adapts a named Sonarr connection for use by a worker. The connection carries the authenticated instance. The gateway controls which operations the caller may use.

- `source.v1.json` records the public operation names, aliases, request contracts and source digests.
- `adapter.py` implements the synchronous worker interface. It validates deadlines, encoded paths, response shapes and error handling.
- `reviewed_actions.py` supplies action metadata for the policy engine. Always enforce caller, account and operation restrictions before dispatch.
- `build_source.py` exports the current contract. It does not regenerate the REST wrappers.

Run `python -m pytest tool_packs/nexus_tools_sonarr/phase5_tests` in a local test environment. The tests use synthetic connections.

A season release query can fan out to sequential episode requests. After a timeout, preserve the unknown outcome. Do not repeat an expensive full scan automatically.
