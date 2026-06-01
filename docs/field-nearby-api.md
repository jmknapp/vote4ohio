# Field proximity API (auth-gated)

Organizer-only endpoint: voters within a radius of a map point or street address. Uses geocoded `address_geocode` rows (`status = 'matched'`).

**Not public** — requires HTTP Basic auth and `FIELD_PASSWORD` in `.env`.

---

## Setup

### 1. Environment variables

Add to `/home/jmknapp/vote4ohio/.env` (and production `/var/www/html/ionic/.env`):

```bash
FIELD_USERNAME=field
FIELD_PASSWORD=your-long-random-secret

# Optional: only allow these Host headers (comma-separated)
# FIELD_HOSTS=field.vote4ohio.com

# Defaults (optional)
FIELD_MAX_RADIUS_MILES=2
FIELD_NEARBY_DEFAULT_LIMIT=200
FIELD_NEARBY_MAX_LIMIT=500
```

Reload the app after changing `.env`:

```bash
./restart.sh
# or production: sudo systemctl restart vote4ohio
```

### 2. MySQL — `voter_geo` table (required for fast queries)

The API does **not** scan all 8M voters with a computed hash join. It uses a pre-built **`voter_geo`** table (~3.6M rows with coordinates).

As MySQL admin:

```bash
mysql -u root -p ohsosvoterfiles < sql/voter_geo.sql
mysql -u root -p < sql/voter_geo_grants.sql
```

Build or refresh after geocoding (or after each SOS voter reload + `seed` + geocode import):

```bash
.venv/bin/python geocode_census.py build-voter-geo
```

The `mysql < sql/voter_geo.sql` step only creates an **empty** table (finishes in a second). **`build-voter-geo`** fills it (~3.6M rows) and may take **10–30+ minutes** — that is the step that matters.

**First output** may take 1–3 minutes while it plans segments; then you should see `segment 1/79: …` lines every minute or two.

**Much faster rebuild** (recommended, one-time as MySQL admin):

```bash
mysql -u root -p ohsosvoterfiles < sql/voters_address_key.sql
```

That adds `voters.address_key` with an index so the build avoids recomputing SHA2 for every row on every run.

If a previous run was interrupted or you see **Lock wait timeout**:

**Only one `build-voter-geo` may run at a time.** A second terminal will block until the first finishes (or times out).

```bash
./scripts/stop-voter-geo-build.sh
```

Then either resume or rebuild:

```bash
.venv/bin/python geocode_census.py build-voter-geo --resume
# or empty table / start over:
.venv/bin/python geocode_census.py build-voter-geo
```

Do **not** use `--replace` while another build is running (that runs `DELETE` and waits for locks).

As MySQL root if it still hangs:

```sql
SHOW PROCESSLIST;
KILL <Id>;   -- row blocked on voter_geo
```

Verify:

```bash
mysql -u bluewave -p ohsosvoterfiles -e "SELECT COUNT(*) FROM voter_geo;"
```

Expect about **3.5–3.6 million** rows. Nearby queries should then return in **under a few seconds** instead of ~60s.

The app user must already have `SELECT` on `voters` and `address_geocode` (see `sql/address_geocode_grants.sql`).

### 3. HTTPS

Use **HTTPS** in production so Basic auth credentials are not sent in clear text. Apache in front of gunicorn is fine (same as the main site).

### 4. Optional dedicated hostname

You can proxy a subdomain to the same gunicorn app and restrict the API with `FIELD_HOSTS`:

```apache
# field.vote4ohio.com → same backend as vote4ohio.com
ProxyPass / http://127.0.0.1:5322/
```

Set `FIELD_HOSTS=field.vote4ohio.com` so `/api/field/nearby` returns 403 on the public site even if someone guesses the URL.

---

## Endpoint

```
GET /api/field/nearby
Authorization: Basic base64(FIELD_USERNAME:FIELD_PASSWORD)
```

### Anchor (pick one)

**Coordinates** (map click, GPS, geocoded landmark):

| Parameter | Required | Description |
|-----------|----------|-------------|
| `lat` | yes | Latitude (decimal degrees) |
| `lon` | yes | Longitude (decimal degrees) |

**Street address** (uses your Census geocode table):

| Parameter | Required | Description |
|-----------|----------|-------------|
| `street` or `streetaddress` | yes | Street line |
| `city` | city or zip | City |
| `zip` | city or zip | ZIP (5-digit) |
| `state` | no | Defaults to `OH` |

Do not send both coordinate and address anchors in one request.

### Search options

| Parameter | Default | Description |
|-----------|---------|-------------|
| `miles` | `1` | Radius in miles (max `FIELD_MAX_RADIUS_MILES`, default 2) |
| `limit` | `200` | Max voters returned (cap `FIELD_NEARBY_MAX_LIMIT`, default 500) |
| `party` | (all) | `D`, `R`, `L`, `G`, and/or `U` (unaffiliated), comma-separated |
| `status` or `voter_status` | (all) | Exact `VOTER_STATUS`, e.g. `ACTIVE` |

### Example requests

By coordinates (Akron area):

```bash
curl -sS -u 'field:YOUR_PASSWORD' \
  'https://vote4ohio.com/api/field/nearby?lat=41.0814&lon=-81.5190&miles=1&party=D&limit=100'
```

By canvass staging address:

```bash
curl -sS -u 'field:YOUR_PASSWORD' \
  'https://vote4ohio.com/api/field/nearby?street=1808+BIG+THREE+MILE+RD&city=ABERDEEN&zip=45101&miles=0.5'
```

### Example response

```json
{
  "anchor": {
    "latitude": 41.0814,
    "longitude": -81.519,
    "source": "coordinates"
  },
  "radius_miles": 1.0,
  "count": 42,
  "max": 100,
  "voters": [
    {
      "id": "OH0000000000",
      "name": "Jane Q Public",
      "address": "123 MAIN ST",
      "address2": "APT 2",
      "location": "Akron (Summit)",
      "party": "D",
      "age": 54,
      "voter_status": "ACTIVE",
      "distance_miles": 0.312
    }
  ]
}
```

Results are sorted by `distance_miles` ascending. Only geocoded (`matched`) addresses are included.

### Errors

| HTTP | Meaning |
|------|---------|
| 401 | Missing or wrong Basic auth |
| 403 | Host not in `FIELD_HOSTS` |
| 503 | `FIELD_PASSWORD` not set |
| 400 | Invalid parameters or anchor address not geocoded |

---

## Security notes

- **Separate password** from `ANALYTICS_PASSWORD` so you can revoke field access independently.
- **Small radius cap** (`FIELD_MAX_RADIUS_MILES=2`) limits bulk scraping per request.
- **Result cap** (`limit` ≤ 500) bounds each response.
- Do not expose this URL on the public help page; share credentials only with trusted organizers.
- Responses omit full DOB and district detail (lighter than `/api/voter/<id>`).

---

## Related docs

- [geocode-update-process.md](geocode-update-process.md) — loading and refreshing coordinates
- [geocoding.md](geocoding.md) — join SQL and overview
