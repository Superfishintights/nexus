# Nexus MATCHi tools

One read-only tool exposes Game4Padel Draycott's public MATCHi schedule. It
requires no account or credentials. The facility, sport and URLs are fixed.

```python
RESULT = load_tool("matchi.get_availability")(
    "2026-11-08", start_time="09:00", end_time="15:30", duration=90
)
```

Use an exact `YYYY-MM-DD` date from today through 14 days ahead, inclusive.
Clock arguments use `HH:MM` in Europe/London. The requested duration is exact,
30 to 240 minutes in 30-minute steps. Every returned interval must fit wholly
between the earliest start and latest finish. Times include the London offset.

`data.availability` contains only durations explicitly advertised by MATCHi.
Each venue/date row has `slots`, court/resource metadata, source URL and fetch
time. Slots retain `starts_at`, `ends_at`, `duration`, currency, the exact public
slot quote when available, and separate price source/fetch time.
`booking_duration_confirmed=true` means MATCHi advertised that duration. It
does not mean a booking exists or checkout will succeed.

`data.contiguous_candidates` holds assembled windows separately. Their
`booking_duration_confirmed` is false and their price is null. Do not merge
them into confirmed availability, extrapolate prices, or calculate per-player
costs. Court format and player count remain unknown. A valid empty schedule is
successful, with empty slot lists in the existing venue/date rows.

The provider makes one public schedule GET and at most one public price GET,
with at most 24 exact advertised slot IDs. Each request has a 20-second timeout.
It performs no retries, booking, reservation, payment, login, account action or
message. Its fixed User-Agent identifies only the adapter, not the user.

Invalid input raises `ValueError`. Unavailable or changed schedule responses
and transport failures propagate as tool errors. They never become successful
empty availability. A failed or unusable price response leaves prices unknown
while preserving the successfully read schedule. Consumers must tolerate the
optional `meta.priced_count` field being absent.

The parser requires the returned active sport tab to match Draycott facility
2669, the requested date and padel sport 5. An inactive Padel link does not satisfy
that check. A wrong, blank or missing active sport fails explicitly.

## Provider source and installation

`provider.py` is a byte-for-byte snapshot of the self-contained
`playtomic_bot/matchi.py`. `upstream.json` records its source path, date and SHA-256.
The Nexus deployment has no installed `playtomic_bot` package, so this pack
ships only that reviewed module. It does not import or copy the upstream CLI,
commands, Playtomic config, workers or venue registry. Update the snapshot
deliberately with its provenance and tests when the provider changes.

Install this package and append `nexus_tools_matchi` to the existing
`NEXUS_TOOL_PACKAGES` list. Keep all existing package entries. Runtime dependencies
are Nexus core and `requests>=2.31`. No new service is required.

The public website response is not a stable published API. This wrapper
preserves the reviewed provider's contract rather than adding a generic MATCHi
client. Exact freshness is reported in each response; old validation results
do not prove current availability or price.
