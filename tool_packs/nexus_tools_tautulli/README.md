# nexus_tools_tautulli

Install with:

```bash
pip install -e .
```

Then add this package root to `NEXUS_TOOL_PACKAGES`.

The pack covers the 123 commands listed by Tautulli v2.19.2. The legacy
`get_apikey`, `get_synced_items` and `delete_synced_item` commands require
an older server. Their existing Nexus names remain discoverable.

`create_docs_md` returns the server's text. Download and image commands
return a dictionary with `encoding`, `data`, `size_bytes` and `content_type`.
The data field contains base64. JSON responses such as image hash results
retain their usual shape. Large files remain subject to the gateway result limit.

See the [upstream API implementation](https://github.com/Tautulli/Tautulli/blob/master/plexpy/api2.py) and [packaged operations](nexus_tools_tautulli/openapi.json) for supported command shapes.
