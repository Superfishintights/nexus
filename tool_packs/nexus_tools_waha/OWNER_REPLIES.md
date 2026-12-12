# Inactive Shoresy owner replies

This extension is implemented and tested locally. It is not enabled or deployed
to the shared gateway. The existing logical Shoresy route remains read-only.
No real WhatsApp message, webhook, sender or service was activated for this work.

The separate tool accepts only a quoted text reply to the configured owner.
It has no recipient argument and requires explicit `session="shoresy"`.

```python
load_tool("waha.send_owner_reply")(
    origin_message_id="false_123456789@lid_ORIGINAL",
    text="Reviewed reply text",
    request_id="stable-outbox-record-id",
    session="shoresy",
)
load_tool("waha.get_owner_reply_receipt")(
    "stable-outbox-record-id", session="shoresy"
)
```

`request_id` accepts 1 to 128 letters, digits, dots, underscores, colons or
hyphens, starting with a letter or digit. Reply text is nonblank and at most
4,000 characters. Preserve the original full incoming message ID. Phone and LID
IDs are supported, but every LID must resolve through the same verified Shoresy
backend to the configured owner. An unverified alias is refused.

Before a first attempt, the route checks both account identities, requires a
distinct working Shoresy account, and re-fetches the exact incoming message.
The origin must belong to the owner DM, be incoming text addressed to Shoresy,
and be within the last 24 hours. Five minutes of future-clock allowance is
permitted. Existing `!paddy` and `!plex` messages remain with their handlers.
Groups, arbitrary recipients, media, mentions and link previews are excluded.
All guard reads and the one text POST refuse redirects. Account identity is
checked again immediately before the POST.

## Durable outcomes

The tool returns `request_id`, `status`, `session`, `origin_message_id`,
`message_id`, `retry_allowed`, `duplicate` and `reason`.

| Status | Meaning |
| --- | --- |
| `disabled` | This call sent nothing and did not consult the ledger. An earlier attempt may still exist. |
| `not_found` | The current preserved ledger has no record for this request. Receipt lookup only. |
| `submitted` | WAHA returned a valid outgoing owner-chat message ID. This does not prove delivery or reading. |
| `uncertain` | The request was claimed but its outcome cannot be established. No automatic retry is allowed. |

The private SQLite ledger commits the stable request ID and a digest of the
origin and text before calling WAHA. It does not store the reply body. Repeating
the same request ID and content returns its stored outcome. Changing the content
under an existing ID fails. A timeout, invalid acknowledgement or interrupted
process leaves the request uncertain. An in-flight duplicate is also uncertain
until the first attempt records its result. `retry_allowed` is always false.

This is at most one attempt per preserved request ID, not provider-wide
idempotency or exactly-once delivery. A new ID can produce a new attempt. Never
change IDs to retry an uncertain request. Never discard, restore an older copy
of, or switch away from this ledger while a sender can run. The ledger binds to
the configured account pair and refuses reuse for a different pair. Receipt
lookup reports local evidence; it does not contact WhatsApp for delivery status.

Preflight failures raise before a new claim. Once the claim exists, even an
error during the final identity check is conservatively held as uncertain.
Raw exception bodies and credentials do not enter receipts.
