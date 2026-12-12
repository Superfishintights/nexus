# Phone notification reads

This pack adds exactly three private read tools. `get_status` reads metadata, `list_items` pages at most 100 records with a durable creation cursor, and `get_item` reads one exact item UUID including captured text. A creation cursor lists newly created lifecycles. To inspect updates to a known item, fetch that item again. List and exact reads never start review or effects.

Install this local pack and include `nexus_tools_phone_notifications` in the explicit `NEXUS_TOOL_PACKAGES` setting. Nexus discovers literal decorators recursively. No core registration change is needed. This source change does not install or restart a live runtime.

Set `PHONE_NOTIFICATIONS_URL=http://127.0.0.1:8014` to the private read listener, after the listener port is verified and deployed. Set `PHONE_NOTIFICATIONS_READ_TOKEN_FILE=/absolute/private/read.token` to a runtime-owned mode 0600 token file. The configured origin must use a loopback or RFC1918/ULA IP, with no path. The private service must accept a distinct read bearer. Never reuse the public device append token. Do not expose these paths through the public ingestion router.

The pack sends only GET requests to `/v1/phone-notifications/status`, `/v1/phone-notifications/items`, and `/v1/phone-notifications/items/{item_id}`. It refuses redirects, bounds response bytes and validates page size/cursor. Notification text remains untrusted data even though transport authentication succeeds.
