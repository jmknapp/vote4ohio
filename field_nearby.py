"""Proximity search for organizer / field tools (auth-gated API)."""

from __future__ import annotations

import math
import os
from typing import Any

from geocode_lib import address_key, normalize_parts

# SQL expression for voters alias `v` — must match geocode seed / docs.
ADDRESS_KEY_SQL_V = """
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

DEFAULT_MAX_RADIUS = float(os.environ.get("FIELD_MAX_RADIUS_MILES", "2"))
DEFAULT_LIMIT = int(os.environ.get("FIELD_NEARBY_DEFAULT_LIMIT", "200"))
MAX_LIMIT = int(os.environ.get("FIELD_NEARBY_MAX_LIMIT", "500"))

MILES_PER_DEG_LAT = 69.0


def _parse_float(name: str, raw: str | None) -> float:
    if raw is None or not str(raw).strip():
        raise ValueError(f"Missing or invalid {name}.")
    try:
        return float(str(raw).strip())
    except ValueError as exc:
        raise ValueError(f"Invalid {name}.") from exc


def bounding_box(lat: float, lon: float, miles: float) -> tuple[float, float, float, float]:
    lat_delta = miles / MILES_PER_DEG_LAT
    cos_lat = math.cos(math.radians(lat))
    lon_delta = miles / (MILES_PER_DEG_LAT * cos_lat) if cos_lat > 1e-6 else miles / MILES_PER_DEG_LAT
    return (
        lat - lat_delta,
        lat + lat_delta,
        lon - lon_delta,
        lon + lon_delta,
    )


def parse_nearby_args(args: dict[str, str]) -> dict[str, Any]:
    """Validate query parameters for /api/field/nearby."""
    lat_raw = (args.get("lat") or "").strip()
    lon_raw = (args.get("lon") or "").strip()
    street = (args.get("street") or args.get("streetaddress") or "").strip()
    city = (args.get("city") or "").strip()
    zipcode = (args.get("zip") or "").strip()
    state = (args.get("state") or "").strip() or None

    anchor_from_address = bool(street or city or zipcode)
    anchor_from_coords = bool(lat_raw or lon_raw)

    if anchor_from_coords and anchor_from_address:
        raise ValueError("Use either lat/lon or street/city/zip, not both.")
    if not anchor_from_coords and not anchor_from_address:
        raise ValueError("Provide lat and lon, or street plus city or zip.")

    miles = _parse_float("miles", args.get("miles")) if (args.get("miles") or "").strip() else 1.0
    max_radius = DEFAULT_MAX_RADIUS
    if miles <= 0 or miles > max_radius:
        raise ValueError(f"miles must be between 0 and {max_radius}.")

    limit_raw = (args.get("limit") or "").strip()
    limit = int(limit_raw) if limit_raw else DEFAULT_LIMIT
    if limit < 1 or limit > MAX_LIMIT:
        raise ValueError(f"limit must be between 1 and {MAX_LIMIT}.")

    party = (args.get("party") or "").strip().upper()
    parties: list[str] = []
    if party:
        for code in re_split_party(party):
            if code not in ("D", "R", "L", "G", "U"):
                raise ValueError("party must be D, R, L, G, and/or U (comma-separated).")
            parties.append(code)

    voter_status = (args.get("status") or args.get("voter_status") or "").strip()

    result: dict[str, Any] = {
        "miles": miles,
        "limit": limit,
        "parties": parties,
        "voter_status": voter_status or None,
    }

    if anchor_from_coords:
        if not lat_raw or not lon_raw:
            raise ValueError("Both lat and lon are required.")
        lat = _parse_float("lat", lat_raw)
        lon = _parse_float("lon", lon_raw)
        if lat < -90 or lat > 90 or lon < -180 or lon > 180:
            raise ValueError("lat/lon out of range.")
        result["lat"] = lat
        result["lon"] = lon
        result["anchor_mode"] = "coordinates"
    else:
        parts = normalize_parts(street, city, state, zipcode)
        if not parts:
            raise ValueError("street plus city or zip is required for address anchor.")
        key = address_key(street, city, state, zipcode)
        if not key:
            raise ValueError("Could not normalize anchor address.")
        result["address_key"] = key
        result["anchor_mode"] = "address"
        result["anchor_address"] = {
            "street": parts[0],
            "city": parts[1],
            "state": parts[2],
            "zip": parts[3],
        }

    return result


def re_split_party(party: str) -> list[str]:
    return [p.strip().upper() for p in party.replace(" ", ",").split(",") if p.strip()]


def voter_geo_ready(conn: Any) -> bool:
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT 1
            FROM information_schema.tables
            WHERE table_schema = DATABASE() AND table_name = 'voter_geo'
            LIMIT 1
            """
        )
        return cur.fetchone() is not None


def voter_geo_row_count(conn: Any) -> int:
    with conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) AS n FROM voter_geo")
        row = cur.fetchone()
    return int(row["n"]) if row else 0


def party_filter_clauses(
    column: str,
    parties: list[str],
) -> tuple[list[str], list[Any]]:
    if not parties:
        return [], []
    parts: list[str] = []
    values: list[Any] = []
    coded = [p for p in parties if p != "U"]
    if coded:
        parts.append(f"{column} IN ({', '.join(['%s'] * len(coded))})")
        values.extend(coded)
    if "U" in parties:
        parts.append(
            f"({column} IS NULL OR TRIM({column}) = '' "
            f"OR {column} NOT IN ('D', 'R', 'L', 'G'))"
        )
    return [f"({' OR '.join(parts)})"], values


DISTANCE_SQL_G = """(3959 * ACOS(LEAST(1.0, GREATEST(-1.0,
    COS(RADIANS(%s)) * COS(RADIANS(g.latitude))
    * COS(RADIANS(g.longitude) - RADIANS(%s))
    + SIN(RADIANS(%s)) * SIN(RADIANS(g.latitude))
))))"""


def resolve_anchor_coordinates(
    conn: Any,
    params: dict[str, Any],
) -> tuple[float, float, str]:
    if params["anchor_mode"] == "coordinates":
        return params["lat"], params["lon"], "coordinates"

    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT latitude, longitude
            FROM address_geocode
            WHERE address_key = %s AND status = 'matched'
              AND latitude IS NOT NULL AND longitude IS NOT NULL
            LIMIT 1
            """,
            (params["address_key"],),
        )
        row = cur.fetchone()
    if not row:
        raise ValueError(
            "Anchor address is not geocoded (no matched coordinates). "
            "Try lat/lon or another address."
        )
    return float(row["latitude"]), float(row["longitude"]), "address"


def build_nearby_query(
    lat: float,
    lon: float,
    miles: float,
    limit: int,
    parties: list[str],
    voter_status: str | None,
    *,
    use_voter_geo: bool = True,
) -> tuple[str, list[Any]]:
    min_lat, max_lat, min_lon, max_lon = bounding_box(lat, lon, miles)
    dist_args = [lat, lon, lat]

    if use_voter_geo:
        clauses = [
            "g.latitude BETWEEN %s AND %s",
            "g.longitude BETWEEN %s AND %s",
        ]
        values: list[Any] = [min_lat, max_lat, min_lon, max_lon]
        party_clauses, party_vals = party_filter_clauses("g.party_affiliation", parties)
        clauses.extend(party_clauses)
        values.extend(party_vals)
        if voter_status:
            clauses.append("g.voter_status = %s")
            values.append(voter_status)
        sql = f"""
            SELECT v.SOS_VOTERID, v.FIRST_NAME, v.MIDDLE_NAME, v.LAST_NAME,
                   v.RESIDENTIAL_ADDRESS1, v.RESIDENTIAL_SECONDARY_ADDR,
                   v.RESIDENTIAL_CITY, v.county_name,
                   v.PARTY_AFFILIATION, v.VOTER_STATUS,
                   FLOOR(DATEDIFF(CURRENT_DATE(), v.DATE_OF_BIRTH) / 365.25) AS age,
                   {DISTANCE_SQL_G} AS distance_miles
            FROM voter_geo g
            INNER JOIN voters v ON v.SOS_VOTERID = g.sos_voterid
            WHERE {" AND ".join(clauses)}
              AND {DISTANCE_SQL_G} <= %s
            ORDER BY distance_miles
            LIMIT %s
        """
        values = dist_args + values + dist_args + [miles, limit]
        return sql, values

    clauses = [
        "g.status = 'matched'",
        "g.latitude IS NOT NULL",
        "g.longitude IS NOT NULL",
        "g.latitude BETWEEN %s AND %s",
        "g.longitude BETWEEN %s AND %s",
    ]
    values = [min_lat, max_lat, min_lon, max_lon]
    party_clauses, party_vals = party_filter_clauses("v.PARTY_AFFILIATION", parties)
    clauses.extend(party_clauses)
    values.extend(party_vals)
    if voter_status:
        clauses.append("v.VOTER_STATUS = %s")
        values.append(voter_status)
    sql = f"""
        SELECT v.SOS_VOTERID, v.FIRST_NAME, v.MIDDLE_NAME, v.LAST_NAME,
               v.RESIDENTIAL_ADDRESS1, v.RESIDENTIAL_SECONDARY_ADDR,
               v.RESIDENTIAL_CITY, v.county_name,
               v.PARTY_AFFILIATION, v.VOTER_STATUS,
               FLOOR(DATEDIFF(CURRENT_DATE(), v.DATE_OF_BIRTH) / 365.25) AS age,
               {DISTANCE_SQL_G} AS distance_miles
        FROM voters v
        INNER JOIN address_geocode g ON g.address_key = {ADDRESS_KEY_SQL_V}
        WHERE {" AND ".join(clauses)}
          AND {DISTANCE_SQL_G} <= %s
        ORDER BY distance_miles
        LIMIT %s
    """
    values = dist_args + values + dist_args + [miles, limit]
    return sql, values
