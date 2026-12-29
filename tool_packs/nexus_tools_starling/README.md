# Starling for Nexus

Install the pack with Nexus and include `nexus_tools_starling` in
`NEXUS_TOOL_PACKAGES`. Use `STARLING_ACCESS_TOKEN` or `STARLING_TOKEN` for the
normal client. Grant only the tools and account permissions each caller needs.

## Default feed access

If both normal token settings are absent, `starling.query_feed_items_by_category_between`
can use `STARLING_TOKEN_READ_EDIT` for account and feed reads. Prefer a token
limited to the necessary reads. Leave this setting unset to disable the fallback.
Store all tokens outside version control.

Omit both `account_uid` and `category_uid` for this mode. The tool uses
`STARLING_ACCOUNT_UID` when configured, otherwise the first returned account.
The account must have a default category. Set the account explicitly in the
configuration when more than one account is available. For settled transactions,
the provider returns account-wide data and the tool filters by default category
before returning items. The fallback never becomes the shared client and does
not retry a rejected provider request.
