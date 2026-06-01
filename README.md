# vote4ohio

A Flask web application for searching Ohio voter registration data. It provides a
public search interface over a MySQL voter file, per-voter detail with election
participation history, search analytics, a geospatial proximity API for field
canvassing, and an experimental natural-language query ("Ask") feature backed by a
local LLM.

## Features

- **Voter search** (`/`, `/api/search`) — search by name, address, city, etc., with results capped for performance.
- **Voter detail** (`/api/voter/<voter_id>`) — full record plus election participation history.
- **Search analytics** (`/analytics`, `/api/analytics/daily`) — daily search/detail-view counts (HTTP Basic auth, host-restricted).
- **Field / canvassing proximity API** (`/api/field/nearby`) — find registered voters within a radius of an address or coordinates (requires geocoded voter data; HTTP Basic auth).
- **Ask beta** (`/ask`, `/api/ask/beta`) — natural-language → SQL question answering against the voter table via a local [Ollama](https://ollama.com/) model, with rate limiting and row/length/timeout guards.

## Tech stack

- Python 3 / [Flask](https://flask.palletsprojects.com/)
- MySQL (via [PyMySQL](https://pymysql.readthedocs.io/))
- [Gunicorn](https://gunicorn.org/) in production (behind Apache reverse proxy)
- Optional: [Ollama](https://ollama.com/) (default model `sqlcoder:7b`) for the Ask feature
- US Census Geocoder for building the voter geo table (see `docs/geocoding.md`)

## Setup

1. Create and activate a virtual environment, then install dependencies:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

2. Configure environment variables. Copy the example file and fill in your values
   (database credentials, auth passwords, feature flags):

```bash
cp .env.example .env
# edit .env
```

   See `.env.example` for all supported settings, including MySQL connection,
   analytics/field auth, and Ask-beta / Ollama configuration.

3. Ensure the MySQL database (default `ohsosvoterfiles`) is loaded with the voter
   table and any supporting tables. See the `sql/` directory and `docs/` for schema
   and geocoding setup.

## Running

Development server:

```bash
python app.py
# serves on $HOST:$PORT (default 0.0.0.0:8765)
```

Production (Gunicorn):

```bash
gunicorn -c gunicorn.conf.py app:app
# binds to $GUNICORN_BIND (default 127.0.0.1:5322)
```

Helper scripts `restart.sh` and `deploy.sh` are provided for managing the service.
Example systemd unit and Apache proxy config live in `docs/`.

## Project layout

| Path | Description |
| --- | --- |
| `app.py` | Flask app, routes, and search logic |
| `nl_sql.py` | Natural-language → SQL ("Ask") engine |
| `field_nearby.py` | Proximity / canvassing query builder |
| `geocode_census.py`, `geocode_lib.py` | Census-based geocoding of voter addresses |
| `analytics_store.py` | SQLite-backed search analytics |
| `ask_rate_limit.py` | Rate limiting for the Ask beta endpoint |
| `templates/`, `static/` | Front-end templates and assets |
| `sql/` | Database schema and grant scripts |
| `docs/` | Geocoding, deployment, and API documentation |

## Configuration reference

All runtime configuration is via environment variables loaded from `.env`. Key
groups (see `.env.example` for the full list):

- **Database:** `MYSQL_HOST`, `MYSQL_PORT`, `MYSQL_USER`, `MYSQL_PASSWORD`, `MYSQL_DATABASE`
- **Server:** `HOST`, `PORT`, `GUNICORN_BIND`, `GUNICORN_WORKERS`
- **Analytics:** `ANALYTICS_DB_PATH`, `ANALYTICS_HOSTS`, `ANALYTICS_USERNAME`, `ANALYTICS_PASSWORD`
- **Field API:** `FIELD_USERNAME`, `FIELD_PASSWORD`, `FIELD_HOSTS`, `FIELD_MAX_RADIUS_MILES`, `FIELD_NEARBY_*`
- **Ask beta:** `ASK_PUBLIC_ENABLED`, `OLLAMA_URL`, `OLLAMA_MODEL`, `ASK_BETA_*`, `ASK_RATE_LIMIT_PER_HOUR`
