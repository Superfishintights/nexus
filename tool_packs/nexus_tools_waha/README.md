# Nexus WAHA tools

The separately gated owner-only reply extension is documented in
[OWNER_REPLIES.md](OWNER_REPLIES.md). It is disabled by default and does not
relax generic logical Shoresy read-only restrictions. Its two new tools require
an explicit session, fixed verified owner origin and durable request ID.

Curated tools for a private [WAHA](https://waha.devlike.pro/) deployment.

Configuration:

- `WAHA_URL` is WAHA base URL, for example `http://waha.example.com:3000`.
- `WAHA_API_KEY` or `WAHA_API_KEY_FILE` is session-scoped read/send key.
- `WAHA_CONTROL_API_KEY` or `WAHA_CONTROL_API_KEY_FILE` is optional session-scoped control key.
- `WAHA_TIMEOUT_S` is HTTP timeout in seconds; defaults to `30`.
- `WAHA_LOCAL_FILE_MAX_BYTES` is maximum local upload size; defaults to 64 MiB
  and cannot exceed the built-in 128 MiB safety ceiling.

The read/send key should be scoped to one session with only `read` and `send`
permissions. The optional control key should have only the `control` permission.
Neither key needs admin or delete permission.

The omitted `session` remains `default`, the default personal account. To use Shoresy,
pass `session="shoresy"` explicitly. By default both identities use `WAHA_URL`.
Each identity keeps its own read/send key and optional control key. Configure
`WAHA_SESSION_CREDENTIALS_FILE` with an absolute path to a protected JSON file:

```json
{
  "shoresy": {
    "api_key_file": "/run/secrets/waha-shoresy-read-send",
    "control_api_key_file": "/run/secrets/waha-shoresy-control"
  }
}
```

The mapping contains paths to credential files, not credential values.
`default` continues to use the original environment settings above and cannot
be overridden by this file. Unknown sessions, missing keys and empty keys fail
without falling back to the owner's account. Changes to a key file invalidate only
that session's cached client. All referenced paths must be readable inside the
Nexus runtime. No administrative WAHA credential is required by this pack.

`list_sessions()` merges the sessions visible through all configured scoped
keys. `list_sessions(session="shoresy")`, `get_session("shoresy")`,
`get_me("shoresy")` and `get_health(session="shoresy")` inspect one identity.

## Route a secondary identity to a separate WAHA instance

A secondary account can use its own URL and a different backend session name.
This supports a separate CORE instance whose only session is called `default`.
Add all three route fields together, plus `read_only` for a route that must not
send messages or change account state:

```json
{
  "shoresy": {
    "api_key_file": "/run/nexus-secrets/shoresy-webjs.key",
    "base_url": "http://private-container-reachable-forward:33102",
    "backend_session": "default",
    "expected_me_id": "447700900123@c.us",
    "read_only": true
  }
}
```

The account ID above is an example. Use the account ID verified during setup.
The API key and URL must belong to that separate instance. Do not change the
personal default settings or replace existing profile storage. The URL must be
reachable from the Nexus container; a host-loopback forward alone is insufficient
for a container on a Docker bridge network.

Tools still receive `session="shoresy"`. The client translates only the exact
session path component and top-level `session` query/body fields. It leaves
message text, contact names, message IDs, captions, and media URLs unchanged.
Each chat/message request verifies the backend account before it reads data or
writes. Missing or mismatched identity fails without falling back to another
account. Route and credential changes invalidate only that cached client.

Session lists filter each backend's response to its selected account, then return
the logical name. Shoresy's backend `default` therefore cannot overwrite the owner's
logical `default`. Routed session records also include `backendSession`.
`get_me` returns `None` when the backend is unauthenticated and rejects a different
account. Routed health includes `routing.identityVerified`; `status="ok"` alone
only describes server health. Session diagnostics can report a stopped or
unauthenticated session, but data access requires a verified identity.

`read_only=true` rejects non-GET requests before network access. Without it,
writes still require the selected account's key and identity check. Isolated
routes do not expose lifecycle or pairing controls, even if a control key is
configured. Recover or relink the separate backend through its deployment
procedure. Same-host legacy sessions retain their separate control keys. Unsupported
WEBJS operations return the backend error without trying another engine. The
personal durable poll adapter continues to reject logical `shoresy`.

The read-only flag is a Nexus client restriction. It does not change the WAHA
key's server-side permissions.

The client verifies identity immediately before a data request. WAHA does not
offer an atomic identity-check-and-operation API, so account administration must
not relink the backend concurrently with a request.

Three focused operations support account naming and initial pairing:

```python
load_tool("waha.set_profile_name")("Shoresy", session="shoresy")
load_tool("waha.upsert_contact")("447700900123@c.us", "Shoresy")
load_tool("waha.request_pairing_code")("447700900123", session="shoresy")
```

`set_profile_name` changes the selected account's profile. `upsert_contact`
changes the selected account's saved contact name, so omitting its session
edits the owner's personal address book. Verify the account and contact ID before
writing, then read back the name. `request_pairing_code` requires an explicit
session and its control key. It requests linked-device pairing through
`POST /api/:session/auth/request-code` with `phoneNumber` and no `method`.
Enter the returned code in the primary WhatsApp app's linked-device flow.
This operation does not request SMS registration. Session creation remains a
deployment step using WAHA's existing administrative tooling.

Local uploads are available through `send_file_local`, `send_image_local`,
`send_video_local`, and `send_voice_local`. They require an absolute path to a
non-empty regular file, reject final-component symlinks and unsafe filenames,
detect MIME type from the filename unless explicitly overridden, and upload
bounded base64 data directly to the private WAHA API using WAHA's documented
`file.data` contract. Inline images must be preconverted JPEGs; disabling media
conversion assumes WhatsApp-compatible MP4 or OGG/Opus input. Existing URL tools
remain public-HTTP(S)-only and retain their private-network protections.


The 38 canonical tools include live group metadata and participant v2 reads.
`get_group_participants` preserves both `id` and `pn` so a LID does not hide the
person's phone identity. `reply_text` sends a quoted reply through `sendText`,
`set_reaction` uses native WAHA `PUT /api/reaction`, and presence operations use
native WAHA APIs. `send_poll_vote` casts a vote as the linked account.

Native forwarding uses `forward_message(source_chat_id, message_id, chat_id)`.
It fetches and verifies the actual source chat and message before calling
`/api/forwardMessage`. GOWS 2026.9.2 or a compatible engine is required.
The outgoing message retains the native Forwarded label. Unsupported or
archive-only messages fail without copying their text. Optional `outgoing_id`
is a raw alphanumeric stanza ID, not a complete serialized message ID or a
retry guarantee. Inspect destination readback before retrying an uncertain send.

`list_contacts` and `get_contact` provide saved names, push names and exact IDs.
`edit_message` and `delete_message` verify that the message belongs to the
requested chat and was sent by the linked account. Equivalent phone and LID
identities require an explicit live mapping. `delete_message` revokes the
message for everyone, subject to WhatsApp's time limit.

An edit response is the edit protocol message, not a fetched replacement.
GOWS 2026.9.2 accepted the self-chat edit test but its original message readback
kept the old text. Visible editing was not independently verified. Do not treat
the returned mutation ID as proof of display or automatically retry the edit.

`send_poll` and `get_poll_votes` retain the application compatibility API for
stable cursors and original action/option IDs. Configure `WAHA_BRIDGE_URL` and
`WAHA_BRIDGE_TOKEN` or `WAHA_BRIDGE_TOKEN_FILE` to the WAHA-only adapter. These
names are retained for configuration compatibility. Before every operation,
the client requires that the authenticated adapter `/health` reports
`transport: "waha"`. It refuses legacy transport and has no transport fallback.
The adapter sends native GOWS polls, persists context, and normalizes durable
votes. Consumers still validate voter identity, expiry and action ownership.
This adapter belongs to the owner's `default` session. `send_poll` and `get_poll_votes`
accept a session argument but reject nondefault sessions before accessing the
adapter. Ordinary message/media tools, native `send_poll_vote`, replies,
forwarding, contacts, profile operations and lifecycle controls select the
explicit session's credentials.

Session status and configured webhook subscriptions are visible through
`get_session`. The migration adapter receives native `message.any`, `poll.vote`,
`poll.vote.failed` and `session.status` events. WAHA signs their raw JSON bodies
with HMAC SHA-512 in `X-Webhook-Hmac` and identifies the algorithm in
`X-Webhook-Hmac-Algorithm`. Session configuration belongs to the deployment,
not an unguarded tool that might replace existing subscriptions.
