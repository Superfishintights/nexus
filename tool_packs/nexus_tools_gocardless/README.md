# GoCardless Bank Account Data

19 Nexus tools cover the 19 operations in the saved OpenAPI 3.0.3 schema. Each operation has its own module and literal registration metadata. There are no aliases or deprecated placeholders.

Set `GOCARDLESS_SECRET_ID` and `GOCARDLESS_SECRET_KEY` in the existing private Nexus environment file. Optional settings are `GOCARDLESS_URL`, default `https://bankaccountdata.gocardless.com/api/v2`, and `GOCARDLESS_TIMEOUT_S`, default 30 seconds, and `GOCARDLESS_TOKEN_CACHE_FILE`. The default cache is `~/.cache/nexus/gocardless/tokens.json`; the deployed cache is `/run/nexus-state/gocardless/tokens.json`. Add `nexus_tools_gocardless` to `NEXUS_TOOL_PACKAGES`. Do not put secrets in source control.

The shared client acquires and refreshes tokens internally, stores tokens in a runtime-owned mode0600 cache under a mode0700 directory, and prevents HTTP redirects. Authentication tools accept no tokens or credentials and return only authentication status and expiry durations. The file lock prevents fresh tool workers from concurrently renewing tokens. Expiry times persist across processes, and the cache is bound to a hash of the configured credentials and API URL. If a worker has no cached refresh token, its refresh operation obtains a new pair with the configured developer credentials. GET requests retry once after an HTTP 401 and token renewal. Consent writes never retry automatically. A bank can return HTTP 401 when consent expires even while developer authentication succeeds.

Read tools query institutions, agreements, requisitions, account metadata, details, balances and transactions. The transaction filters use YYYY-MM-DD dates. Provider responses retain their original shape. Requisition lists use `limit` and `offset`, and include old connections. Do not assume a historical record grants current account access.

Agreement creation, agreement acceptance, reconfirmation and requisition creation have class `write`. Agreement and requisition deletion have class `destructive`. Token operations have class `admin`. Creating or renewing consent requires the user's approval through the provider and bank flow. Acceptance submits the explicitly supplied end-user IP address and user agent. This pack cannot initiate payments or move funds.

Source schema: `specs/gocardless-bank-account-data.json`. Bulk generator preflight found no collisions, skipped operations or placeholders. Generated modules were then reviewed individually and adapted to the shared authenticated client.
