# Replies to a verified owner message

Follow the [owner tool setup](README.md#owner-only-tools). Copy the
[environment example](owner-reply.env.example) and
[configuration example](owner-reply.config.example.json) to private storage.
Point `WAHA_OWNER_REPLY_CONFIG_FILE` at the absolute JSON path. Set
`owner_chat_id` to the default account's phone ID and `expected_me_id` to
the isolated sender's phone ID. Set a persistent `ledger_path`.
Only `WAHA_OWNER_REPLY_ENABLED=true` permits replies.

```python
load_tool("waha.send_owner_reply")(
    origin_message_id="false_447700900123@c.us_ORIGINAL",
    text="Your request is complete.",
    request_id="reply-1",
    session="notifications",
)
load_tool("waha.get_owner_reply_receipt")("reply-1", session="notifications")
```

Keep the original full message ID. The tool retrieves the message from the
selected account and verifies an incoming direct text from the owner within
the last 24 hours. It allows five minutes of clock skew into the future.
Any LID must resolve to the expected phone ID on the same backend. Groups,
media and messages beginning with `!` after leading whitespace are excluded.

Supply 1 to 4,000 characters of nonblank text without NUL. The tool quotes the
verified message, disables link previews and refuses redirects. The ledger
binds each request ID to the origin and a digest of the content. A duplicate
returns the recorded outcome. Changing the origin or text under that ID fails.

With the gate off, both tools return `disabled` without consulting the ledger.
With the gate on, receipt lookup returns `not_found`, `submitted` or
`uncertain`. An interruption after the durable claim leaves an uncertain
attempt. Preserve the ledger and request ID.
