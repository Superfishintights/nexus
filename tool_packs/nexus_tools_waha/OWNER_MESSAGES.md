# Messages to a fixed owner

Use this route for text that does not need to quote an incoming message.
Follow the [owner tool setup](README.md#owner-only-tools) and copy the
[environment example](owner-message.env.example) and
[configuration example](owner-message.config.example.json) to private storage.
Point `WAHA_OWNER_MESSAGE_CONFIG_FILE` at the absolute JSON path.

Set `owner_account_id` to the default account's phone ID, `sender_account_id`
to the isolated sender's phone ID and `ledger_path` to a persistent absolute
path. Only `WAHA_OWNER_MESSAGE_ENABLED=true` permits new messages.

```python
load_tool("waha.send_owner_message")(
    "Your request is complete.", "message-1", session="notifications"
)
load_tool("waha.get_owner_message_receipt")("message-1", session="notifications")
```

The text must contain 1 to 4,000 characters, include non-whitespace content
and contain no NUL. The caller cannot select a recipient. Link previews are
off. A successful submission requires an outgoing ID for the owner or a
verified LID mapping.

The ledger stores a content digest and one attempt per request ID. Repeating
the same request returns its receipt. Different text under the same ID fails,
even with the gate off. Receipt lookup needs the private configuration and
ledger but works without WAHA credentials or network access. Retain both
files when disabling new messages.
