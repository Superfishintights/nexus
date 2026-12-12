# nexus_tools_qbittorrent

Nexus tool pack for the qBittorrent WebUI API v5.0 documentation.

Configuration is read through `nexus.config.get_setting`:

- `QBITTORRENT_URL`
- `QBITTORRENT_USERNAME`
- `QBITTORRENT_PASSWORD`
- `QBITTORRENT_TIMEOUT_S` optional, default `30`
- `QBITTORRENT_API_PATH` optional, default `/api/v2`

Install with:

```bash
pip install -e .
```

Then add this package root to `NEXUS_TOOL_PACKAGES`.

```bash
export NEXUS_TOOL_PACKAGES="nexus_tools_qbittorrent"
```

The client uses qBittorrent's cookie-based WebUI authentication and logs in lazily before authenticated requests. Tests do not require a live qBittorrent server.

The pack maps all 123 WebUI actions in qBittorrent 5.2.4, Web API 2.15.1.
The `paused` and `root_folder` arguments to `torrent_add` remain available.
They map to the server's `stopped` and `contentLayout` fields.
Torrent exports return base64 data, its byte length and the content type.
The SSL settings reader returns private-key presence alongside the public parameters.

The 5.3.1 controller adds nine actions outside this baseline. These cover
free disk space at a path, completed file downloads, combined speed limits,
session pause and resume, and RSS rule import, export and cloning.
