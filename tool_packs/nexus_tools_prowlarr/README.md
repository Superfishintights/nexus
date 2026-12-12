# nexus_tools_prowlarr

Nexus tool pack for the Prowlarr API.

Configuration is read with `nexus.config.get_setting`:

- `PROWLARR_URL`
- `PROWLARR_API_KEY`

Install with:

```bash
pip install -e .
```

Then add this package root to `NEXUS_TOOL_PACKAGES`.

## API coverage

The pack maps all 129 documented operations in the [official v3.1.0.5799 contract](https://github.com/Prowlarr/Prowlarr/blob/v3.1.0.5799/src/Prowlarr.Api.V1/openapi.json).

Bulk DELETE tools accept selection IDs in a JSON `body`. The existing `params` argument sends query options. Image and other recognised binary responses return `encoding`, `data`, `content_type` and `size_bytes`. The `data` field contains base64.

The backup restore upload tool accepts a ZIP archive in `body={"backup_base64": zip_base64}` and submits it as a multipart file. The upstream controller requires a file even though OpenAPI omits the request body. [Backup controller](https://github.com/Prowlarr/Prowlarr/blob/v3.1.0.5799/src/Prowlarr.Api.V1/System/Backup/BackupController.cs)

The login tool accepts form fields in `body`. It submits the login request for that call. Subsequent calls use the configured API key.
