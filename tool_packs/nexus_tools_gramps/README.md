# Gramps Web for Nexus

Install this pack, include `nexus_tools_gramps` in the gateway pack list and restart immutable deployments. Configure a dedicated Gramps Web editor for a single private tree. Only grant the namespace to trusted callers. Anyone with unrestricted gateway Python can also read provider settings.

Provide `GRAMPS_URL` (server URL with or without /api), `GRAMPS_USERNAME` and either `GRAMPS_PASSWORD_FILE` or `GRAMPS_PASSWORD`. Use HTTPS or a protected local connection. Set `GRAMPS_CA_FILE` for a private CA. The client obtains short-lived tokens from the Gramps Web 3.x API. It never follows redirects.

## Research workflow

1. Check `gramps.get_metadata` and the tree name before editing. Use `gramps.search` or `gramps.list_objects` to find existing records. Pages start at 1. The search index can lag, so prefer direct handle lookups for verification.
2. Use `gramps.create_object` with the singular kind and native Gramps JSON fields below. Use real returned handles for links. Choose the change with action `add` and the requested kind from the receipt. Creating a family also updates its members.
3. Use `gramps.get_object` with the handle, review the record and pass its exact etag to `gramps.update_object` with only the fields to change. Nested objects merge and lists append, except for the date value. Use the Gramps interface to remove or replace existing links. Avoid editing formatted notes without checking style ranges.
4. Verify the result by handle. On an error, inspect the tree and revision history before considering another write.

| Kind | Example data |
| --- | --- |
| person | `{"primary_name":{"first_name":"Alex","surname_list":[{"surname":"Example"}]},"private":true}` |
| family | `{"father_handle":"person1","child_ref_list":[{"ref":"person2"}]}` |
| source | `{"title":"Example register"}` |
| citation | `{"source_handle":"source1","page":"Folio 3"}` |
| event | `{"type":"Birth","date":{"dateval":[2,10,1850,false]},"citation_list":["citation1"]}` |
| note | `{"text":{"string":"Check conflicting dates"},"private":true}` |

A person update can include `{"event_ref_list":[{"ref":"event1","role":"Primary"}],"note_list":["note1"]}`. Add media via `gramps.upload_media` and link with `{"media_list":[{"ref":"media1"}]}`. Upload accepts JPEG, PNG or PDF data. Direct gateway calls have a 256 KiB JSON input limit, so use files below 190 KiB for inline base64. Larger files can be uploaded in Gramps Web. No tool reads a caller-supplied file path or fetches a remote URL.
