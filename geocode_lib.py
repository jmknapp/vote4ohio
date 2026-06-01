"""Shared helpers for Census batch geocoding of Ohio voter addresses."""

from __future__ import annotations

import csv
import hashlib
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

import pymysql
import requests
from dotenv import load_dotenv

_env_file = Path(__file__).resolve().parent / ".env"
if _env_file.is_file() and os.access(_env_file, os.R_OK):
    load_dotenv(_env_file)

PROJECT_ROOT = Path(__file__).resolve().parent
SQL_DIR = PROJECT_ROOT / "sql"
DATA_DIR = PROJECT_ROOT / "data"
BATCH_DIR = DATA_DIR / "geocode_batches"
RESULT_DIR = DATA_DIR / "geocode_results"
BUILD_LOCK_PATH = PROJECT_ROOT / "logs" / "voter_geo_build.pid"

CENSUS_BATCH_URL = (
    "https://geocoding.geo.census.gov/geocoder/locations/addressbatch"
)
CENSUS_BENCHMARK = os.environ.get("CENSUS_BENCHMARK", "4")
BATCH_SIZE = int(os.environ.get("GEOCODE_BATCH_SIZE", "10000"))
SUBMIT_RETRIES = int(os.environ.get("GEOCODE_SUBMIT_RETRIES", "5"))
SUBMIT_RETRY_DELAY = float(os.environ.get("GEOCODE_RETRY_DELAY", "30"))
SUBMIT_TIMEOUT = int(os.environ.get("GEOCODE_SUBMIT_TIMEOUT", "600"))
RETRYABLE_HTTP = {502, 503, 504}

ZIP_RE = re.compile(r"(\d{5})")


def mysql_params() -> dict[str, Any]:
    return {
        "host": os.environ.get("MYSQL_HOST", "localhost"),
        "port": int(os.environ.get("MYSQL_PORT", "3306")),
        "user": os.environ.get("MYSQL_USER", "bluewave"),
        "password": os.environ.get("MYSQL_PASSWORD", ""),
        "database": os.environ.get("MYSQL_DATABASE", "ohsosvoterfiles"),
        "charset": "utf8mb4",
        "cursorclass": pymysql.cursors.DictCursor,
        "autocommit": False,
    }


def connect() -> pymysql.connections.Connection:
    return pymysql.connect(**mysql_params())


def ensure_data_dirs() -> None:
    BATCH_DIR.mkdir(parents=True, exist_ok=True)
    RESULT_DIR.mkdir(parents=True, exist_ok=True)
    BUILD_LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)


def _pid_running(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def acquire_voter_geo_build_lock() -> None:
    """Refuse to start if another build-voter-geo process is running."""
    ensure_data_dirs()
    if BUILD_LOCK_PATH.is_file():
        try:
            old = int(BUILD_LOCK_PATH.read_text(encoding="utf-8").strip())
        except ValueError:
            old = 0
        if old and _pid_running(old):
            raise RuntimeError(
                f"Another build-voter-geo is already running (pid {old}). "
                f"Run: ./scripts/stop-voter-geo-build.sh  or  kill {old}\n"
                "Wait for one build to finish before starting another."
            )
    BUILD_LOCK_PATH.write_text(str(os.getpid()), encoding="utf-8")


def release_voter_geo_build_lock() -> None:
    try:
        if BUILD_LOCK_PATH.is_file():
            if int(BUILD_LOCK_PATH.read_text(encoding="utf-8").strip()) == os.getpid():
                BUILD_LOCK_PATH.unlink()
    except (ValueError, OSError):
        pass


def init_schema(conn: pymysql.connections.Connection) -> None:
    sql_path = SQL_DIR / "address_geocode.sql"
    sql = sql_path.read_text(encoding="utf-8")
    statements = [s.strip() for s in sql.split(";") if s.strip()]
    with conn.cursor() as cur:
        for stmt in statements:
            cur.execute(stmt)
    conn.commit()
    ensure_data_dirs()


def zip5(raw: str | None) -> str:
    if not raw:
        return ""
    cleaned = re.sub(r"[^\d]", "", raw.strip())
    if len(cleaned) >= 5:
        return cleaned[:5]
    m = ZIP_RE.search(raw)
    return m.group(1) if m else ""


def normalize_state(raw: str | None) -> str:
    if not raw or not str(raw).strip():
        return "OH"
    s = str(raw).strip().upper()
    return s[:2] if len(s) >= 2 else "OH"


def normalize_parts(
    address1: str | None,
    city: str | None,
    state: str | None,
    zipcode: str | None,
) -> tuple[str, str, str, str] | None:
    addr = (address1 or "").strip()
    city_val = (city or "").strip()
    state_val = normalize_state(state)
    zip_val = zip5(zipcode)
    if not addr:
        return None
    if not zip_val and not city_val:
        return None
    return addr, city_val, state_val, zip_val


def address_key(
    address1: str | None,
    city: str | None,
    state: str | None,
    zipcode: str | None,
) -> str | None:
    parts = normalize_parts(address1, city, state, zipcode)
    if not parts:
        return None
    addr, city_val, state_val, zip_val = parts
    payload = "|".join(
        [
            addr.upper(),
            city_val.upper(),
            state_val.upper(),
            zip_val,
        ]
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def post_census_batch(
    input_path: Path,
    batch_number: int,
    *,
    max_attempts: int | None = None,
    retry_pause: float | None = None,
    timeout: int | None = None,
) -> tuple[requests.Response | None, str | None]:
    """POST one batch file to Census; retry transient network/server errors."""
    attempts = max_attempts if max_attempts is not None else SUBMIT_RETRIES
    pause = retry_pause if retry_pause is not None else SUBMIT_RETRY_DELAY
    req_timeout = timeout if timeout is not None else SUBMIT_TIMEOUT
    last_error: str | None = None

    for attempt in range(1, attempts + 1):
        try:
            with input_path.open("rb") as fh:
                response = requests.post(
                    CENSUS_BATCH_URL,
                    files={
                        "addressFile": (
                            f"batch_{batch_number:05d}.csv",
                            fh,
                            "text/csv",
                        )
                    },
                    data={"benchmark": CENSUS_BENCHMARK},
                    timeout=req_timeout,
                )
        except requests.exceptions.RequestException as exc:
            last_error = str(exc)
            if attempt < attempts:
                wait = pause * attempt
                print(
                    f"Batch {batch_number:05d}: {exc} — "
                    f"retry {attempt}/{attempts} in {wait:.0f}s",
                    flush=True,
                )
                time.sleep(wait)
                continue
            return None, last_error

        if response.status_code == 200:
            return response, None

        last_error = f"HTTP {response.status_code}: {response.text[:300]}"
        if response.status_code in RETRYABLE_HTTP and attempt < attempts:
            wait = pause * attempt
            print(
                f"Batch {batch_number:05d}: {last_error} — "
                f"retry {attempt}/{attempts} in {wait:.0f}s",
                flush=True,
            )
            time.sleep(wait)
            continue
        return response, last_error

    return None, last_error


def batch_input_path(batch_number: int) -> Path:
    return BATCH_DIR / f"batch_{batch_number:05d}.csv"


def batch_result_path(batch_number: int) -> Path:
    return RESULT_DIR / f"batch_{batch_number:05d}_result.csv"


def write_batch_csv(
    rows: Iterable[dict[str, Any]],
    path: Path,
) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        for row in rows:
            writer.writerow(
                [
                    row["address_key"],
                    row["address1"],
                    row["city"],
                    row["state"],
                    row["zip5"],
                ]
            )
            count += 1
    return count


def parse_census_batch_row(fields: list[str]) -> dict[str, Any]:
    """Parse one Census locations/addressbatch result row."""
    row_id = fields[0].strip().strip('"') if fields else ""
    match_indicator = fields[2].strip().strip('"') if len(fields) > 2 else ""
    match_type = fields[3].strip().strip('"') if len(fields) > 3 else ""
    matched_address = fields[4].strip().strip('"') if len(fields) > 4 else ""
    coords = fields[5].strip().strip('"') if len(fields) > 5 else ""
    tiger_line_id = fields[6].strip().strip('"') if len(fields) > 6 else ""
    tiger_line_side = fields[7].strip().strip('"') if len(fields) > 7 else ""

    latitude = None
    longitude = None
    if coords and "," in coords:
        lon_s, lat_s = coords.split(",", 1)
        try:
            longitude = float(lon_s.strip())
            latitude = float(lat_s.strip())
        except ValueError:
            pass

    status = "nomatch"
    if match_indicator.lower() == "match":
        status = "matched"
    elif match_indicator.lower() == "tie":
        status = "tie"

    return {
        "address_key": row_id,
        "latitude": latitude,
        "longitude": longitude,
        "match_indicator": match_indicator or None,
        "match_type": match_type or None,
        "matched_address": matched_address or None,
        "tiger_line_id": tiger_line_id or None,
        "tiger_line_side": tiger_line_side or None,
        "status": status,
    }


def read_census_result(path: Path) -> list[dict[str, Any]]:
    text = path.read_text(encoding="utf-8", errors="replace")
    rows: list[dict[str, Any]] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        fields = next(csv.reader([line]))
        rows.append(parse_census_batch_row(fields))
    return rows


SEED_SQL = """
INSERT IGNORE INTO address_geocode (address_key, address1, city, state, zip5, status)
SELECT DISTINCT
    SHA2(
        CONCAT_WS(
            '|',
            UPPER(TRIM(IFNULL(RESIDENTIAL_ADDRESS1, ''))),
            UPPER(TRIM(IFNULL(RESIDENTIAL_CITY, ''))),
            UPPER(
                IF(
                    IFNULL(TRIM(RESIDENTIAL_STATE), '') = '',
                    'OH',
                    LEFT(TRIM(RESIDENTIAL_STATE), 2)
                )
            ),
            LEFT(
                REPLACE(
                    REPLACE(IFNULL(TRIM(RESIDENTIAL_ZIP), ''), '-', ''),
                    ' ',
                    ''
                ),
                5
            )
        ),
        256
    ) AS address_key,
    TRIM(RESIDENTIAL_ADDRESS1) AS address1,
    TRIM(RESIDENTIAL_CITY) AS city,
    IF(
        IFNULL(TRIM(RESIDENTIAL_STATE), '') = '',
        'OH',
        LEFT(TRIM(RESIDENTIAL_STATE), 2)
    ) AS state,
    LEFT(
        REPLACE(
            REPLACE(IFNULL(TRIM(RESIDENTIAL_ZIP), ''), '-', ''),
            ' ',
            ''
        ),
        5
    ) AS zip5,
    'pending' AS status
FROM voters
WHERE TRIM(IFNULL(RESIDENTIAL_ADDRESS1, '')) <> ''
  AND (
        LEFT(
            REPLACE(
                REPLACE(IFNULL(TRIM(RESIDENTIAL_ZIP), ''), '-', ''),
                ' ',
                ''
            ),
            5
        ) <> ''
        OR TRIM(IFNULL(RESIDENTIAL_CITY, '')) <> ''
  )
"""

# Same address-key expression as field_nearby.ADDRESS_KEY_SQL_V (voters alias v).
VOTER_ADDRESS_KEY_SQL = """
SHA2(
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
            REPLACE(
                REPLACE(IFNULL(TRIM(v.RESIDENTIAL_ZIP), ''), '-', ''),
                ' ',
                ''
            ),
            5
        )
    ),
    256
)
"""

VOTER_GEO_SEGMENT_VOTERS = int(os.environ.get("VOTER_GEO_SEGMENT_VOTERS", "100000"))


def voters_has_address_key(conn: Any) -> bool:
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT 1
            FROM information_schema.columns
            WHERE table_schema = DATABASE()
              AND table_name = 'voters'
              AND column_name = 'address_key'
            LIMIT 1
            """
        )
        return cur.fetchone() is not None


def voter_geo_join_sql(use_address_key_column: bool) -> str:
    if use_address_key_column:
        return "g.address_key = v.address_key"
    return f"g.address_key = {VOTER_ADDRESS_KEY_SQL}"


def build_voter_geo_segment_sql(use_address_key_column: bool) -> str:
    join = voter_geo_join_sql(use_address_key_column)
    return f"""
INSERT INTO voter_geo (sos_voterid, address_key, latitude, longitude, party_affiliation, voter_status)
SELECT v.SOS_VOTERID, g.address_key, g.latitude, g.longitude,
       v.PARTY_AFFILIATION, v.VOTER_STATUS
FROM voters v
INNER JOIN address_geocode g ON {join}
WHERE g.status = 'matched'
  AND g.latitude IS NOT NULL
  AND g.longitude IS NOT NULL
  AND v.SOS_VOTERID > %s
  AND (%s IS NULL OR v.SOS_VOTERID <= %s)
"""


def compute_voter_segments(
    conn: Any,
    voters_per_segment: int,
) -> list[tuple[str, str | None]]:
    """Split voters into SOS_VOTERID ranges (~100k rows each) for progress + bounded work."""
    print(
        f"Computing voter ID segments (~{voters_per_segment:,} voters each)…",
        flush=True,
    )
    segments: list[tuple[str, str | None]] = []
    low = ""
    n = 0
    while True:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT SOS_VOTERID AS id
                FROM voters
                WHERE SOS_VOTERID > %s
                ORDER BY SOS_VOTERID
                LIMIT 1 OFFSET %s
                """,
                (low, voters_per_segment - 1),
            )
            row = cur.fetchone()
        if not row:
            segments.append((low, None))
            break
        high = row["id"]
        segments.append((low, high))
        low = high
        n += 1
        if n % 20 == 0:
            print(f"  … {n} segments planned (through {high})", flush=True)
    print(f"  {len(segments)} segments to process", flush=True)
    return segments
