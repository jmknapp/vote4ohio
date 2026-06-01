# Voter address geocoding (Census batch, free)

Geocode Ohio voter **residential** addresses with the free [U.S. Census batch geocoder](https://geocoding.geo.census.gov/geocoder/). Coordinates are stored in `address_geocode` and joined to `voters` by a normalized address key (street + city + state + zip5 — **not** apartment/unit).

**Operational guide (setup, initial run, SOS updates, troubleshooting):** [geocode-update-process.md](geocode-update-process.md)

## Setup

```bash
cd /home/jmknapp/vote4ohio
.venv/bin/pip install -r requirements.txt
```

Create tables (needs a MySQL admin; `bluewave` is read-only on `voters` today):

```bash
mysql -u root -p ohsosvoterfiles < sql/address_geocode.sql
mysql -u root -p < sql/address_geocode_grants.sql
```

The grants file gives `bluewave` `SELECT`, `INSERT`, and `UPDATE` on the two geocode tables (required for `seed`, `export-batches`, and `import`). Without it you will see:

`SELECT command denied to user 'bluewave'@'localhost' for table 'address_geocode'`

Uses `MYSQL_*` from `.env` (same as the web app).

## Workflow

| Step | Command | Notes |
|------|---------|--------|
| 1. Create tables | `python geocode_census.py init` | Once |
| 2. Load distinct addresses | `python geocode_census.py seed` | ~4M unique rows; may take several minutes |
| 3. Write CSV batches (10k each) | `python geocode_census.py export-batches` | Add `--max-batches 10` to test first |
| 4. Submit to Census | `python geocode_census.py submit --all --delay 3` | ~430 files at full scale; polite delay between posts |
| 5. Import results | `python geocode_census.py import --all` | |
| 6. Progress | `python geocode_census.py status` | |

### Background run (recommended for full pipeline)

`scripts/geocode_run.sh` wraps export / submit / import with logs under `logs/` and **nohup** for submit (safe over SSH):

```bash
./scripts/geocode_run.sh export          # foreground; tee to logs/geocode-export.log
./scripts/geocode_run.sh submit          # background; pid in logs/geocode-submit.pid
tail -f logs/geocode-submit.log          # monitor
./scripts/geocode_run.sh wait-submit     # optional: block until submit done
./scripts/geocode_run.sh import
./scripts/geocode_run.sh status

# Or export + start submit in one step:
./scripts/geocode_run.sh all
```

Set `GEOCODE_SUBMIT_DELAY=5` (or higher) if Census closes connections. Submit retries transient errors automatically (`GEOCODE_SUBMIT_RETRIES`, `GEOCODE_RETRY_DELAY`). Re-run `./scripts/geocode_run.sh submit` after a crash — finished batches stay `submitted`, only `exported`/`failed` are retried.

Files:

- Input CSVs: `data/geocode_batches/batch_NNNNN.csv`
- Census responses: `data/geocode_results/batch_NNNNN_result.csv`

Re-run failed / unmatched:

```bash
python geocode_census.py reset-failed
python geocode_census.py export-batches
```

## Join voters to coordinates

```sql
SELECT v.SOS_VOTERID,
       v.FIRST_NAME,
       v.LAST_NAME,
       v.RESIDENTIAL_ADDRESS1,
       v.RESIDENTIAL_CITY,
       v.RESIDENTIAL_ZIP,
       g.latitude,
       g.longitude,
       g.match_indicator,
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
     );
```

Only rows with `g.status = 'matched'` and non-null `latitude`/`longitude` should be used for maps.

## Environment (optional)

| Variable | Default | Purpose |
|----------|---------|---------|
| `CENSUS_BENCHMARK` | `4` | Census locator benchmark ID (`Public_AR_Current`) |
| `GEOCODE_BATCH_SIZE` | `10000` | Max rows per batch file |

## Scale and cost

- **Cost:** $0 (Census service)
- **Unique addresses:** ~4.3M (deduped from ~7.9M voters)
- **Batch files:** ~430 at 10k per file
- **Match quality:** TIGER street-range interpolation; rural / odd addresses may be `nomatch` or `tie`

Do not use public OpenStreetMap Nominatim for bulk runs; this pipeline is designed for Census batch only.
