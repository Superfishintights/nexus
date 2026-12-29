# Playtomic

Run `nexus install playtomic` in the checkout. The image starts with an empty venue list. It does not search for clubs based on your location.

Set `PLAYTOMIC_VENUE_REGISTRY` to an absolute JSON file path in the gateway. For Compose, put the file at `secrets/venues.json` and set `PLAYTOMIC_VENUE_REGISTRY=/run/nexus-secrets/venues.json`. Use only the venues you intend to query. Keep this list outside Git. Each entry needs a Playtomic tenant ID. For example, replace the placeholders in the following file with the published values for your venue.

```json
[
  {
    "tenant_id": "example-tenant",
    "tenant_uid": "example-uid",
    "tenant_name": "Example Sports Club",
    "slug": "example-club",
    "default_currency": "GBP",
    "resources": []
  }
]
```

Check `playtomic.list_venues` before looking up availability. The provider uses London time. Venue access, available court data and supported searches depend on the public service. A failed lookup does not establish that the venue is fully booked. This pack does not make bookings. Sending an availability notification is a separate, explicitly authorised action and requires a configured notification destination.
