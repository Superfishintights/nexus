# nexus_tools_n8n

Install with:

```bash
pip install -e .
```

Then add this package root to `NEXUS_TOOL_PACKAGES`.

## Release coverage

On 11 December 2026, the deployed n8n 1.123.5 public API specification contained
42 operations. The pack covers those routes and 17 additional operations in its
bundled specification. On 1.123.5, the bundled data-table routes, credential
list and update, execution tag and stop operations, and project member listing
are absent from the deployed specification. A credential-list read returned
HTTP 405 and a data-table list read returned HTTP 404.

Workflow creation resolves supplied tag names or IDs using the tag list. Scope
the API key for tag listing and workflow tag assignment when using this option.
Tag assignment and activation are separate operations after the workflow save.
If one fails, the error identifies the saved workflow so it can be inspected
before retrying.
