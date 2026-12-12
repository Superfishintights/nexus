# nexus_tools_sonarr

Install with:

```bash
pip install -e .
```

Then add this package root to `NEXUS_TOOL_PACKAGES`.

## API coverage

The pack maps the 221 non-deprecated operations under `/api/v3` and `/ping` in the [official v4.0.20.3014 contract](https://github.com/Sonarr/Sonarr/blob/v4.0.20.3014/src/Sonarr.Api.V3/openapi.json).

Bulk DELETE tools accept selection IDs in a JSON `body`. The existing `params` argument sends query options. Image and other recognised binary responses return `encoding`, `data`, `content_type` and `size_bytes`. The `data` field contains base64.

The backup restore upload tool accepts a ZIP archive in `body={"backup_base64": zip_base64}` and submits it as a multipart file. The upstream controller requires a file even though OpenAPI omits the request body. [Backup controller](https://github.com/Sonarr/Sonarr/blob/v4.0.20.3014/src/Sonarr.Api.V3/System/Backup/BackupController.cs)
