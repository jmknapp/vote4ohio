# Geocoding update process

This document describes how to maintain voter address coordinates in Vote4Ohio when the Ohio Secretary of State voter file is refreshed. It covers one-time setup, the initial bulk run, and **incremental updates** after each new `voters` load.

Coordinates come from the free [U.S. Census batch geocoder](https://geocoding.geo.census.gov/geocoder/). Results live in `address_geocode` and are joined to `voters` by a normalized address key (street + city + state + zip5). Apartment/unit lines are **not** part of the key.

See also: [geocoding.md](geocoding.md) (overview), [field-nearby-api.md](field-nearby-api.md) (auth-gated proximity search).

---

## Overview

```
voters (reload)  →  seed  →  export-batches  →  submit (Census)  →  import  →  address_geocode
                         ↑
                    INSERT IGNORE — only new address keys become pending
```

| Table | Role |
|-------|------|
| `voters` | Source voter registration data (reloaded on each SOS update) |
| `address_geocode` | One row per distinct residential address; lat/lon and match status |
| `geocode_batch` | Tracks each 10,000-address CSV sent to Census |

**Important:** The pipeline does **not** modify `voters`. It only adds or updates rows in `address_geocode`.

---

## One-time setup

Run once on a new server or database.

### 1. Python dependencies

```bash
cd /home/jmknapp/vote4ohio
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

### 2. MySQL tables and grants

The app user (`bluewave` in `.env`) needs `SELECT` on `voters` and `SELECT`, `INSERT`, `UPDATE` on the geocode tables. Table creation requires a MySQL admin account.

```bash
mysql -u root -p ohsosvoterfiles < sql/address_geocode.sql
mysql -u root -p < sql/address_geocode_grants.sql
```

If `bluewave` lacks `CREATE`, use the SQL files above instead of `python geocode_census.py init`.

### 3. Environment

Uses the same `MYSQL_*` variables as the web app (`.env` in the project root).

Optional tuning for Census API stability:

| Variable | Default | Purpose |
|----------|---------|---------|
| `GEOCODE_SUBMIT_DELAY` | `5` | Seconds between successful batch uploads |
| `GEOCODE_SUBMIT_RETRIES` | `5` | Attempts per batch on network/502/503/504 errors |
| `GEOCODE_RETRY_DELAY` | `30` | Base seconds between retries (× attempt number) |
| `GEOCODE_BATCH_SIZE` | `10000` | Max addresses per CSV (Census limit) |
| `CENSUS_BENCHMARK` | `4` | Census locator benchmark (`Public_AR_Current`) |

---

## Initial bulk geocoding (first time only)

After the first full `voters` load and one-time setup:

```bash
cd /home/jmknapp/vote4ohio

.venv/bin/python geocode_census.py seed          # ~3–5 min for ~3.7M unique addresses
./scripts/geocode_run.sh export                  # writes CSVs under data/geocode_batches/
./scripts/geocode_run.sh submit                  # background; ~4–6 hours for ~374 batches
./scripts/geocode_run.sh wait-submit             # optional: wait until submit finishes
./scripts/geocode_run.sh import                  # load results into MySQL; ~1–2 hours
./scripts/geocode_run.sh status
```

**Done when** `status` shows no `pending` or `batched`, only `matched` / `nomatch` / `tie`, and `geocode_batch` shows all rows `imported`.

Example completed totals (May 2026 run):

| Status | Count |
|--------|------:|
| matched | 3,589,377 |
| nomatch | 119,899 |
| tie | 22,763 |

---

## Updating after a new voter file

Whenever you reload or replace `voters` with a newer SOS extract, run the steps below. Only **new or changed** addresses are geocoded; existing keys are skipped.

### Step 1: Load the new voter data

Use your normal process to import the new file into `ohsosvoterfiles.voters` (full replace or merge, however you already maintain the table). This document does not cover SOS import itself.

### Step 2: Seed new addresses

```bash
cd /home/jmknapp/vote4ohio
.venv/bin/python geocode_census.py seed
```

- Scans all rows in `voters` and computes a normalized `address_key` (SHA-256).
- **`INSERT IGNORE`** — addresses already in `address_geocode` are unchanged.
- New keys are inserted with `status = 'pending'`.
- Typically fast (seconds to a few minutes) if only thousands of addresses changed.

### Step 3: Check how much work is needed

```bash
./scripts/geocode_run.sh status
```

| If you see… | Action |
|-------------|--------|
| `pending` > 0 | Continue with export → submit → import |
| No `pending`, only `matched` / `nomatch` / `tie` | **Nothing to do** — no new addresses |
| `batched` > 0 | A previous run stopped mid-export; run `export` again or finish submit/import |
| `submitted` > 0 in `geocode_batch` | Submit finished but import did not; run `./scripts/geocode_run.sh import` |

### Step 4: Export, submit, and import (only if pending > 0)

```bash
./scripts/geocode_run.sh export      # pending → batched; creates batch CSVs
./scripts/geocode_run.sh submit      # uploads to Census in background
tail -f logs/geocode-submit.log      # monitor progress

./scripts/geocode_run.sh wait-submit # optional
./scripts/geocode_run.sh import      # submitted → matched/nomatch/tie
./scripts/geocode_run.sh status
```

For a small delta (e.g. a few thousand new addresses), this may be only **one batch** (~1 minute submit + import), not hundreds.

### What counts as “new”

| Change | Geocoding behavior |
|--------|-------------------|
| New voter at an address already in `address_geocode` | No new row; voter joins to existing coordinates |
| New voter at a new address | New `pending` row → geocoded on next pipeline run |
| Voter moved (address fields changed) | New `address_key` → geocoded; old key row remains unused |
| Voter removed from file | Old `address_geocode` row may remain (harmless) |

`RESIDENTIAL_SECONDARY_ADDR` (apartment, unit) is **not** used in the address key. Units at the same street address share one coordinate.

---

## Command reference

### Wrapper script (recommended)

```bash
./scripts/geocode_run.sh export
./scripts/geocode_run.sh submit
./scripts/geocode_run.sh wait-submit
./scripts/geocode_run.sh import
./scripts/geocode_run.sh status
./scripts/geocode_run.sh all          # export + submit (background) only
```

Logs: `logs/geocode-export.log`, `logs/geocode-submit.log`, `logs/geocode-import.log`  
Submit PID: `logs/geocode-submit.pid` (remove when submit is done: `rm -f logs/geocode-submit.pid`)

### Direct Python CLI

```bash
.venv/bin/python geocode_census.py seed
.venv/bin/python geocode_census.py export-batches [--max-batches N]
.venv/bin/python geocode_census.py submit --all [--delay 5] [--retries 5] [--retry-delay 30]
.venv/bin/python geocode_census.py submit --batch N
.venv/bin/python geocode_census.py import --all
.venv/bin/python geocode_census.py import --batch N
.venv/bin/python geocode_census.py status
.venv/bin/python geocode_census.py reset-failed   # nomatch/tie → pending for retry
```

### File locations

| Path | Contents |
|------|----------|
| `data/geocode_batches/batch_NNNNN.csv` | Input sent to Census |
| `data/geocode_results/batch_NNNNN_result.csv` | Census response (kept for re-import) |
| `sql/address_geocode.sql` | Table definitions |
| `sql/address_geocode_grants.sql` | App user grants |

These data directories are gitignored.

---

## Status fields explained

### `address_geocode.status`

| Status | Meaning |
|--------|---------|
| `pending` | Known address, not yet exported to a batch CSV |
| `batched` | Assigned to a batch file; waiting for submit/import |
| `matched` | Census returned coordinates |
| `nomatch` | Census could not match the address |
| `tie` | Ambiguous match |
| `error` | Rare; import or processing issue |

For maps and distance work, use **`matched`** with non-null `latitude` and `longitude`.

### `geocode_batch.status`

| Status | Meaning |
|--------|---------|
| `exported` | CSV written; ready for Census upload |
| `submitted` | Census returned a result file; ready for import |
| `imported` | Results loaded into `address_geocode` |
| `failed` | Upload failed after retries; safe to re-run `submit` |

---

## Troubleshooting

### Submit stopped or crashed

Re-run submit. Batches already `submitted` are skipped; only `exported` and `failed` are retried.

```bash
rm -f logs/geocode-submit.pid   # if a stale pid file remains
./scripts/geocode_run.sh submit
```

If Census returns many 502s or disconnects, slow down:

```bash
GEOCODE_SUBMIT_DELAY=8 GEOCODE_RETRY_DELAY=45 ./scripts/geocode_run.sh submit
```

### Import incomplete

If `status` shows many `batched` addresses but `geocode_batch` has many `submitted` and few `imported`, run import again:

```bash
./scripts/geocode_run.sh import
```

Import is idempotent for already-`imported` batches.

### Retry unmatched addresses (optional)

To send `nomatch` and `tie` rows through Census again:

```bash
.venv/bin/python geocode_census.py reset-failed
./scripts/geocode_run.sh export
./scripts/geocode_run.sh submit
./scripts/geocode_run.sh import
```

Match rates on the second pass are usually low; use only if you need maximum coverage.

### MySQL permission errors

```
SELECT command denied ... address_geocode
```

Run `sql/address_geocode_grants.sql` as MySQL admin.

### `ONLY_FULL_GROUP_BY` on seed

The current `seed` command uses `SELECT DISTINCT` (fixed). Update `geocode_lib.py` if you see SQL 1055 on an older copy.

---

## Using coordinates in queries

Join voters to geocoded addresses (same key logic as `seed`):

```sql
SELECT v.SOS_VOTERID,
       v.FIRST_NAME,
       v.LAST_NAME,
       v.RESIDENTIAL_ADDRESS1,
       v.RESIDENTIAL_CITY,
       v.RESIDENTIAL_ZIP,
       g.latitude,
       g.longitude,
       g.status AS geocode_status
FROM voters v
LEFT JOIN address_geocode g
  ON g.address_key = SHA2(
       CONCAT_WS(
         '|',
         UPPER(TRIM(IFNULL(v.RESIDENTIAL_ADDRESS1, ''))),
         UPPER(TRIM(IFNULL(v.RESIDENTIAL_CITY, ''))),
         UPPER(
           IF(
             IFNULL(TRIM(v.RESIDENTIAL_STATE), '') = '',
             'OH',
             LEFT(TRIM(v.RESIDENTIAL_STATE), 2)
           )
         ),
         LEFT(
           REPLACE(REPLACE(IFNULL(TRIM(v.RESIDENTIAL_ZIP), ''), '-', ''), ' ', ''),
           5
         )
       ),
       256
     )
WHERE g.status = 'matched';
```

~7.9M voters share ~3.7M distinct addresses, so the join is efficient on `address_key` (primary key).

---

## Suggested checklist (each SOS update)

1. [ ] Import new data into `voters`
2. [ ] `python geocode_census.py seed`
3. [ ] `./scripts/geocode_run.sh status` — note `pending` count
4. [ ] If `pending` > 0: `export` → `submit` → `import`
5. [ ] Confirm `status`: no `pending`/`batched`; review `matched` vs `nomatch`/`tie`
6. [ ] `rm -f logs/geocode-submit.pid` after submit completes
7. [ ] `python geocode_census.py build-voter-geo` — fast field proximity API ([field-nearby-api.md](field-nearby-api.md))

---

## Automation (optional)

Example monthly cron after voter reload (adjust paths and timing):

```cron
# 2 AM on the 1st — after your voter import job
0 2 1 * * cd /home/jmknapp/vote4ohio && .venv/bin/python geocode_census.py seed >> logs/geocode-cron.log 2>&1
```

A separate job can check `pending` count and run `export` / `submit` / `import` only when needed, or you can run the shell steps manually for each release.

---

## Cost and limits

- **Cost:** $0 (Census geocoder)
- **Census limit:** 10,000 addresses per batch file
- **Quality:** TIGER street-range interpolation; ~96% match rate on Ohio voter addresses in the initial run
- **Do not** bulk-geocode via public OpenStreetMap Nominatim (usage policy forbids it)
