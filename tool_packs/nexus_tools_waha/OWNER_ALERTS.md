# Alerts from a trusted source

Follow the [owner tool setup](README.md#owner-only-tools). Copy the
[environment example](owner-alert.env.example) and
[configuration example](owner-alert.config.example.json) to private storage.
Set `WAHA_OWNER_ALERT_CONFIG_FILE` to the absolute JSON path. Only
`WAHA_OWNER_ALERT_ENABLED=true` permits new alerts.

Use the same verified owner phone ID for `owner_chat_id`, `owner_sender_id`
and `owner_account_id`. Set `sender_account_id` to the distinct isolated
sender's phone ID. Set a persistent `ledger_path` and agree on a
`policy_version` with the intent source.

```python
load_tool("waha.send_owner_alert")("alert-1", "request-1", session="notifications")
load_tool("waha.get_owner_alert_receipt")("request-1", session="notifications")
```

The caller supplies only the alert ID, its committed request ID and the
explicit session. The trusted source supplies the immutable text and account
bindings. Use a dedicated read-only bearer token in `intent_token_file` with
mode `0600`. Set `intent_base_url` to an HTTP or HTTPS origin with a loopback,
RFC 1918 or IPv6 unique local address. Omit credentials, paths, queries and
fragments. Redirects are refused.

## Source contract

`GET /v1/private/owner-alert-intents/{alert_id}` must return a JSON object
no larger than 64 KiB. Include these fields and no others except the optional
pair below.

- `schema_version` equal to `1`, `alert_id`, `request_id`, `work_id` and
  `source_refs` containing 1 to 100 nonempty objects.
- `owner_chat_id`, `owner_sender_id`, `owner_account_id`, `sender_account_id`,
  `session` and `policy_version` matching the configuration.
- `eligible` equal to `true`, `not_before` and `expires_at` with RFC 3339
  time zone offsets. The start is inclusive and the end is exclusive.
- `body` containing 1 to 4,000 characters with nonblank content and no NUL.
- `payload_hash` containing the lowercase SHA-256 hex digest of the other
  fields. Serialize as UTF-8 JSON with sorted keys, compact separators and
  `ensure_ascii=False`. The digest checks content integrity. Authenticate the
  source separately.

Optional `question_id` and positive integer `question_revision` must appear
together. For new submissions, an authenticated GET of the same path with
`/eligibility` appended must return `{"eligible": true}` only while sending
is permitted. The tool checks this before claiming the attempt and again
before submitting it. An unavailable or negative check blocks the send.

Each alert ID and request ID belongs to one attempt. Keep the original intent
available for duplicate checks, even after expiry. With the gate off, repeated
requests and receipt lookups use the local ledger without contacting the
source or WAHA. Preserve uncertain attempts and never assign replacement IDs.

## Existing producers

Set `WAHA_OWNER_SENDER_SESSION` to the exact pre-existing, non-default session. Keep the same account IDs and ledger. If your existing configuration uses `<session>_account_id`, keep that field in both the private configuration and the signed-off alert record. Its name is part of the payload digest. The gateway requires one matching sender field and refuses ambiguous or mismatched names. New configurations use `sender_account_id`. Never rename fields in a pending record or replay a previous submission.
