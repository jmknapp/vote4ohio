"""Ohio voter registration search (vote4ohio)."""

from __future__ import annotations

import os
import re
from datetime import date, datetime
from functools import lru_cache, wraps
from pathlib import Path
from typing import Any, Callable

import pymysql
import requests
from dotenv import load_dotenv
from flask import Flask, Response, jsonify, redirect, render_template, request

from analytics_store import (
    daily_detail_counts,
    daily_search_counts,
    init_db,
    record_detail_view,
    record_search,
)
from ask_rate_limit import check_and_record, init_db as init_ask_rate_db
from field_nearby import (
    build_nearby_query,
    parse_nearby_args,
    resolve_anchor_coordinates,
    voter_geo_ready,
    voter_geo_row_count,
)
from nl_sql import answer_question, public_ask_enabled

_env_file = Path(__file__).resolve().parent / ".env"
if _env_file.is_file() and os.access(_env_file, os.R_OK):
    load_dotenv(_env_file)

MAX_RESULTS = 1000

ELECTION_COLUMN_RE = re.compile(r"^(PRIMARY|GENERAL|SPECIAL)_\d{8}$")

# Fallback if SHOW COLUMNS is unavailable; normally election columns are read from voters.
ELECTIONS: dict[str, list[str]] = {
    "2026": ["SPECIAL_01062026", "SPECIAL_02032026", "PRIMARY_05052026"],
    "2025": ["SPECIAL_01072025", "PRIMARY_05062025", "SPECIAL_08052025",
             "PRIMARY_09092025", "GENERAL_11042025"],
    "2024": ["SPECIAL_02272024", "PRIMARY_03192024", "GENERAL_06112024", "GENERAL_11052024"],
    "2023": ["SPECIAL_02282023", "PRIMARY_05022023", "SPECIAL_08082023",
             "SPECIAL_09122023", "PRIMARY_10032023", "GENERAL_11072023", "SPECIAL_12052023"],
    "2022": ["PRIMARY_05032022", "PRIMARY_08022022", "GENERAL_11082022"],
    "2021": ["PRIMARY_05042021", "PRIMARY_08032021", "PRIMARY_09142021", "GENERAL_11022021"],
    "2020": ["PRIMARY_03172020", "GENERAL_11032020"],
    "2019": ["PRIMARY_05072019", "PRIMARY_09102019", "GENERAL_11052019"],
    "2018": ["PRIMARY_05082018", "GENERAL_08072018", "GENERAL_11062018"],
    "2017": ["PRIMARY_05022017", "PRIMARY_09122017", "GENERAL_11072017"],
    "2016": ["PRIMARY_03152016", "GENERAL_06072016", "PRIMARY_09132016", "GENERAL_11082016"],
    "2015": ["PRIMARY_05052015", "PRIMARY_09152015", "GENERAL_11032015"],
    "2014": ["PRIMARY_05062014", "GENERAL_11042014"],
    "2013": ["PRIMARY_05072013", "PRIMARY_09102013", "PRIMARY_10012013", "GENERAL_11052013"],
    "2012": ["PRIMARY_03062012", "GENERAL_11062012"],
    "2011": ["PRIMARY_05032011", "PRIMARY_09132011", "GENERAL_11082011"],
    "2010": ["PRIMARY_05042010", "PRIMARY_07132010", "PRIMARY_09072010", "GENERAL_11022010"],
    "2009": ["PRIMARY_05052009", "PRIMARY_09082009", "PRIMARY_09152009",
             "PRIMARY_09292009", "GENERAL_11032009"],
    "2008": ["PRIMARY_03042008", "PRIMARY_10142008", "GENERAL_11042008", "GENERAL_11182008"],
    "2007": ["PRIMARY_05082007", "PRIMARY_09112007", "GENERAL_11062007",
             "PRIMARY_11062007", "GENERAL_12112007"],
    "2006": ["SPECIAL_02072006", "PRIMARY_05022006", "GENERAL_11072006"],
    "2005": ["SPECIAL_02082005", "PRIMARY_05032005", "PRIMARY_09132005", "GENERAL_11082005"],
    "2004": ["PRIMARY_03022004", "GENERAL_11022004"],
    "2003": ["SPECIAL_05062003", "GENERAL_11042003"],
    "2002": ["PRIMARY_05072002", "GENERAL_11052002"],
    "2001": ["SPECIAL_05082001", "GENERAL_11062001"],
    "2000": ["PRIMARY_03072000", "GENERAL_11072000"],
}

_FALLBACK_ELECTION_COLUMNS = sorted({col for cols in ELECTIONS.values() for col in cols})

PARTY_LABELS = {
    "D": "Democratic",
    "R": "Republican",
    "L": "Libertarian",
    "G": "Green",
}

FIELD_MAP = {
    "firstname": "FIRST_NAME",
    "lastname": "LAST_NAME",
    "streetaddress": "RESIDENTIAL_ADDRESS1",
    "city": "RESIDENTIAL_CITY",
    "zip": "RESIDENTIAL_ZIP",
    "birthdate": "DATE_OF_BIRTH",
}

NAME_FIELDS = {"FIRST_NAME", "LAST_NAME"}

app = Flask(__name__)
app.config["TEMPLATES_AUTO_RELOAD"] = True

init_db()
init_ask_rate_db()


def analytics_hosts() -> set[str]:
    raw = os.environ.get("ANALYTICS_HOSTS", "nokings.vote4ohio.com")
    return {h.strip().lower() for h in raw.split(",") if h.strip()}


def is_analytics_host() -> bool:
    host = request.host.split(":")[0].lower()
    return host in analytics_hosts()


def _http_basic_auth(
    view: Callable,
    *,
    password_env: str,
    username_env: str,
    realm: str,
    missing_msg: str,
) -> Callable:
    @wraps(view)
    def wrapped(*args: Any, **kwargs: Any):
        password = os.environ.get(password_env, "")
        if not password:
            return Response(missing_msg, status=503, mimetype="text/plain")
        username = os.environ.get(username_env, "admin")
        auth = request.authorization
        if not auth or auth.username != username or auth.password != password:
            return Response(
                "Authentication required.",
                status=401,
                headers={"WWW-Authenticate": f'Basic realm="{realm}"'},
            )
        return view(*args, **kwargs)

    return wrapped


def analytics_auth_required(view: Callable) -> Callable:
    return _http_basic_auth(
        view,
        password_env="ANALYTICS_PASSWORD",
        username_env="ANALYTICS_USERNAME",
        realm="Vote4Ohio Analytics",
        missing_msg="Analytics password not configured (set ANALYTICS_PASSWORD).",
    )


def field_hosts() -> set[str]:
    raw = os.environ.get("FIELD_HOSTS", "")
    return {h.strip().lower() for h in raw.split(",") if h.strip()}


def field_host_allowed() -> bool:
    allowed = field_hosts()
    if not allowed:
        return True
    host = request.host.split(":")[0].lower()
    return host in allowed


def field_auth_required(view: Callable) -> Callable:
    @wraps(view)
    def host_check(*args: Any, **kwargs: Any):
        if not field_host_allowed():
            return Response("Forbidden.", status=403, mimetype="text/plain")
        return view(*args, **kwargs)

    return _http_basic_auth(
        host_check,
        password_env="FIELD_PASSWORD",
        username_env="FIELD_USERNAME",
        realm="Vote4Ohio Field",
        missing_msg="Field API password not configured (set FIELD_PASSWORD).",
    )


def mysql_params() -> dict[str, Any]:
    return {
        "host": os.environ.get("MYSQL_HOST", "localhost"),
        "port": int(os.environ.get("MYSQL_PORT", "3306")),
        "user": os.environ.get("MYSQL_USER", "bluewave"),
        "password": os.environ.get("MYSQL_PASSWORD", ""),
        "database": os.environ.get("MYSQL_DATABASE", "ohsosvoterfiles"),
        "charset": "utf8mb4",
        "cursorclass": pymysql.cursors.DictCursor,
    }


@lru_cache(maxsize=1)
def get_election_columns() -> tuple[str, ...]:
    """Election vote columns from voters table (PRIMARY_/GENERAL_/SPECIAL_ + MMDDYYYY)."""
    try:
        conn = pymysql.connect(**mysql_params())
        try:
            with conn.cursor() as cur:
                cur.execute("SHOW COLUMNS FROM voters")
                cols = [
                    row["Field"]
                    for row in cur.fetchall()
                    if ELECTION_COLUMN_RE.match(row["Field"])
                ]
        finally:
            conn.close()
        if cols:
            return tuple(sorted(set(cols) | set(_FALLBACK_ELECTION_COLUMNS)))
    except pymysql.err.Error:
        pass
    return tuple(_FALLBACK_ELECTION_COLUMNS)


def normalize_name(value: str) -> str:
    value = value.replace("-", " ")
    return value.replace("'", "")


def prepare_term(value: str, column: str) -> tuple[str, str]:
    """Return (operator, bound value) for = or LIKE."""
    value = value.strip()
    if column in NAME_FIELDS:
        value = normalize_name(value)

    if re.search(r"[*?%_]", value):
        pattern = value.replace("*", "%").replace("?", "_")
        return "LIKE", pattern
    return "=", value


def parse_birthdate_search(value: str) -> str:
    """Parse mm/dd/yyyy for DATE_OF_BIRTH equality search."""
    value = value.strip()
    match = re.match(r"^(\d{1,2})/(\d{1,2})/(\d{4})$", value)
    if not match:
        raise ValueError("Birthdate must be entered as mm/dd/yyyy.")
    month, day, year = (int(match.group(1)), int(match.group(2)), int(match.group(3)))
    try:
        return date(year, month, day).isoformat()
    except ValueError as exc:
        raise ValueError("Birthdate is not a valid calendar date.") from exc


def build_query(params: dict[str, str]) -> tuple[str, list[Any]]:
    clauses: list[str] = []
    values: list[Any] = []

    for param, column in FIELD_MAP.items():
        raw = (params.get(param) or "").strip()
        if not raw:
            continue
        if column == "DATE_OF_BIRTH":
            bound = parse_birthdate_search(raw)
            clauses.append(f"{column} = %s")
            values.append(bound)
            continue
        op, bound = prepare_term(raw, column)
        clauses.append(f"{column} {op} %s")
        values.append(bound)

    if not clauses:
        raise ValueError("Enter at least one search field.")

    sql = """
        SELECT SOS_VOTERID, FIRST_NAME, MIDDLE_NAME, LAST_NAME,
               RESIDENTIAL_ADDRESS1, RESIDENTIAL_SECONDARY_ADDR,
               RESIDENTIAL_CITY, county_name,
               PARTY_AFFILIATION, VOTER_STATUS,
               FLOOR(DATEDIFF(CURRENT_DATE(), DATE_OF_BIRTH) / 365.25) AS age
        FROM voters
        WHERE """ + " AND ".join(clauses) + """
        ORDER BY LAST_NAME, FIRST_NAME
        LIMIT %s
    """
    values.append(MAX_RESULTS)
    return sql, values


def format_name(row: dict[str, Any]) -> str:
    parts = [
        (row.get("FIRST_NAME") or "").strip(),
        (row.get("MIDDLE_NAME") or "").strip(),
        (row.get("LAST_NAME") or "").strip(),
    ]
    return " ".join(p for p in parts if p)


def party_code(raw: str | None) -> str:
    code = (raw or "").strip().upper()
    return code if code in ("D", "R", "L", "G") else "U"


def party_label(code: str) -> str:
    return PARTY_LABELS.get(code, "none")


def format_long_date(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        d = value.date()
    elif isinstance(value, date):
        d = value
    else:
        try:
            d = date.fromisoformat(str(value)[:10])
        except ValueError:
            return str(value)
    return d.strftime("%B %-d, %Y") if os.name != "nt" else d.strftime("%B %d, %Y").replace(" 0", " ")


def pad_district(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    if text.isdigit() and len(text) < 2:
        return text.zfill(2)
    return text


def election_month(column: str) -> int:
    return int(column[8:10]) - 1


def election_year(column: str) -> int:
    return int(column[-4:])


def elections_by_calendar_year() -> dict[int, list[str]]:
    """Group election columns by the year embedded in the column name (MMDDYYYY)."""
    grouped: dict[int, list[str]] = {}
    for col in get_election_columns():
        year = election_year(col)
        grouped.setdefault(year, []).append(col)
    current_year = date.today().year
    grouped.setdefault(current_year, [])
    return grouped


def row_vote(row: dict[str, Any], column: str) -> str:
    val = row.get(column)
    if val is None:
        val = row.get(column.lower())
    return (val or "").strip()


def compute_minyear(row: dict[str, Any], regyear: int) -> int:
    minyear = max(regyear, 2000)
    for columns in elections_by_calendar_year().values():
        for col in columns:
            if row_vote(row, col):
                minyear = min(minyear, election_year(col))
    return minyear


def vote_mark(vote: str) -> str:
    if vote == "D":
        return "dem"
    if vote == "R":
        return "rep"
    return "vote"


def build_voting_history(row: dict[str, Any], regyear: int) -> list[dict[str, Any]]:
    minyear = compute_minyear(row, regyear)
    history: list[dict[str, Any]] = []
    by_year = elections_by_calendar_year()

    for year in sorted(by_year.keys(), reverse=True):
        if year < minyear:
            continue
        marks: list[str | None] = [None] * 12
        for col in by_year[year]:
            vote = row_vote(row, col)
            if not vote:
                continue
            month = election_month(col)
            if month < 0 or month > 11:
                continue
            marks[month] = vote_mark(vote)
        cells = [{"mark": mark or "none"} for mark in marks]
        history.append({"year": year, "cells": cells})

    return history


def serialize_voter_detail(row: dict[str, Any]) -> dict[str, Any]:
    reg = row.get("REGISTRATION_DATE")
    regyear = reg.year if hasattr(reg, "year") else int(str(reg)[:4])
    if regyear < 2000:
        regyear = 2000

    city = (row.get("RESIDENTIAL_CITY") or "").strip()
    state = (row.get("RESIDENTIAL_STATE") or "OH").strip()
    zipcode = (row.get("RESIDENTIAL_ZIP") or "").strip()
    party = party_code(row.get("PARTY_AFFILIATION"))

    return {
        "id": row.get("SOS_VOTERID"),
        "name": format_name(row),
        "address": (row.get("RESIDENTIAL_ADDRESS1") or "").strip(),
        "address2": (row.get("RESIDENTIAL_SECONDARY_ADDR") or "").strip(),
        "city_line": f"{city}, {state} {zipcode}".strip(", "),
        "party": party,
        "party_label": party_label(party),
        "state_voter_id": row.get("SOS_VOTERID"),
        "birthdate": format_long_date(dob := row.get("DATE_OF_BIRTH")),
        "date_of_birth": (
            dob.isoformat()
            if hasattr(dob, "isoformat")
            else (str(dob)[:10] if dob else None)
        ),
        "registration_date": format_long_date(reg),
        "voter_status": (row.get("VOTER_STATUS") or "").strip(),
        "last_vote": format_long_date(row.get("lastvote")),
        "county": (row.get("county_name") or "").strip(),
        "precinct": (row.get("PRECINCT_NAME") or "").strip(),
        "districts": {
            "us_house": pad_district(row.get("CONGRESSIONAL_DISTRICT")),
            "oh_house": pad_district(row.get("STATE_REPRESENTATIVE_DISTRICT")),
            "oh_senate": pad_district(row.get("STATE_SENATE_DISTRICT")),
        },
        "voting_history": build_voting_history(row, regyear),
    }


@app.route("/")
def index():
    if is_analytics_host():
        return analytics_dashboard()
    return render_template("index.html")


@app.route("/searchform")
@app.route("/searchform/")
def searchform():
    """Legacy path used in printed materials; send users to the main search page."""
    if is_analytics_host():
        return analytics_dashboard()
    if request.query_string:
        return redirect(f"/?{request.query_string.decode()}", code=302)
    return redirect("/", code=302)


@app.route("/analytics")
@analytics_auth_required
def analytics_dashboard():
    return render_template("analytics.html")


@app.route("/api/field/nearby")
@field_auth_required
def api_field_nearby():
    """Voters within radius of a point (organizer / canvassing; auth required)."""
    try:
        params = parse_nearby_args(request.args)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    try:
        conn = pymysql.connect(**mysql_params())
    except pymysql.err.OperationalError as exc:
        return jsonify({"error": f"Database connection failed: {exc}"}), 503

    try:
        use_voter_geo = voter_geo_ready(conn)
        if use_voter_geo and voter_geo_row_count(conn) == 0:
            use_voter_geo = False
        if not use_voter_geo:
            return jsonify(
                {
                    "error": (
                        "voter_geo table is missing or empty. "
                        "Run: mysql ... < sql/voter_geo.sql && "
                        "python geocode_census.py build-voter-geo"
                    ),
                }
            ), 503

        lat, lon, anchor_source = resolve_anchor_coordinates(conn, params)
        sql, values = build_nearby_query(
            lat,
            lon,
            params["miles"],
            params["limit"],
            params["parties"],
            params["voter_status"],
            use_voter_geo=use_voter_geo,
        )
        with conn.cursor() as cur:
            cur.execute(sql, values)
            rows = cur.fetchall()
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    finally:
        conn.close()

    voters = []
    for row in rows:
        city = (row.get("RESIDENTIAL_CITY") or "").strip()
        county = (row.get("county_name") or "").strip()
        location = f"{city} ({county})" if county else city
        dist = row.get("distance_miles")
        status = (row.get("VOTER_STATUS") or "").strip()
        voters.append(
            {
                "id": row.get("SOS_VOTERID"),
                "name": format_name(row),
                "address": (row.get("RESIDENTIAL_ADDRESS1") or "").strip(),
                "address2": (row.get("RESIDENTIAL_SECONDARY_ADDR") or "").strip(),
                "location": location,
                "party": party_code(row.get("PARTY_AFFILIATION")),
                "age": int(row["age"]) if row.get("age") is not None else None,
                "voter_status": status,
                "distance_miles": round(float(dist), 3) if dist is not None else None,
            }
        )

    payload: dict[str, Any] = {
        "anchor": {"latitude": lat, "longitude": lon, "source": anchor_source},
        "radius_miles": params["miles"],
        "count": len(voters),
        "max": params["limit"],
        "voters": voters,
    }
    if params.get("anchor_address"):
        payload["anchor"]["address"] = params["anchor_address"]
    return jsonify(payload)


@app.route("/api/analytics/daily")
@analytics_auth_required
def api_analytics_daily():
    searches = daily_search_counts(14)
    details = daily_detail_counts(14)
    return jsonify(
        {
            "searches": {
                "days": searches,
                "total": sum(d["count"] for d in searches),
            },
            "details": {
                "days": details,
                "total": sum(d["count"] for d in details),
            },
            # Legacy field for older clients
            "days": searches,
            "total": sum(d["count"] for d in searches),
        }
    )


@app.route("/help")
def help_page():
    return render_template("help.html")


@app.route("/ask")
def ask_page():
    if is_analytics_host():
        return redirect("/", code=302)
    return render_template("ask.html", ask_enabled=public_ask_enabled())


def _client_ip() -> str:
    forwarded = (request.headers.get("X-Forwarded-For") or "").split(",")[0].strip()
    return forwarded or (request.remote_addr or "unknown")


@app.route("/api/ask/beta", methods=["POST"])
def api_ask_beta():
    """Public beta: natural language → SQL (read-only, rate-limited)."""
    if not public_ask_enabled():
        return jsonify({"error": "Ask beta is currently disabled."}), 503

    allowed, rate_info = check_and_record(_client_ip())
    if not allowed:
        return jsonify(
            {
                "error": (
                    f"Rate limit exceeded ({rate_info['limit']} questions per hour). "
                    "Try again later."
                ),
                "rate_limit": rate_info,
            }
        ), 429

    body = request.get_json(silent=True) or {}
    question = (body.get("question") or "").strip()

    try:
        payload = answer_question(question)
        payload["rate_limit"] = rate_info
        payload["beta"] = True
        return jsonify(payload)
    except ValueError as exc:
        return jsonify({"error": str(exc), "rate_limit": rate_info}), 400
    except requests.RequestException:
        app.logger.exception("Ask beta: Ollama request failed")
        return jsonify(
            {"error": "LLM service unavailable. Is Ollama running?", "rate_limit": rate_info}
        ), 503
    except pymysql.err.OperationalError as exc:
        if exc.args and exc.args[0] == 3024:
            return jsonify(
                {
                    "error": (
                        "Query took too long. Try a narrower question "
                        "(e.g. include county_name like Franklin, city, or ZIP)."
                    ),
                    "rate_limit": rate_info,
                }
            ), 400
        return jsonify(
            {"error": f"Database error: {exc}", "rate_limit": rate_info}
        ), 400
    except pymysql.err.Error as exc:
        return jsonify(
            {"error": f"Database error: {exc}", "rate_limit": rate_info}
        ), 400
    except Exception:
        app.logger.exception("Ask beta failed")
        return jsonify({"error": "Ask beta failed.", "rate_limit": rate_info}), 500


@app.route("/api/search")
def search():
    try:
        sql, values = build_query(request.args)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    try:
        record_search()
    except OSError:
        app.logger.exception("Failed to record search analytics")

    try:
        conn = pymysql.connect(**mysql_params())
    except pymysql.err.OperationalError as exc:
        return jsonify({"error": f"Database connection failed: {exc}"}), 503

    try:
        with conn.cursor() as cur:
            cur.execute(sql, values)
            rows = cur.fetchall()
    finally:
        conn.close()

    voters = []
    for row in rows:
        city = (row.get("RESIDENTIAL_CITY") or "").strip()
        county = (row.get("county_name") or "").strip()
        location = f"{city} ({county})" if county else city
        age = row.get("age")
        status = (row.get("VOTER_STATUS") or "").strip()
        voters.append(
            {
                "id": row.get("SOS_VOTERID"),
                "name": format_name(row),
                "address": (row.get("RESIDENTIAL_ADDRESS1") or "").strip(),
                "address2": (row.get("RESIDENTIAL_SECONDARY_ADDR") or "").strip(),
                "location": location,
                "party": party_code(row.get("PARTY_AFFILIATION")),
                "age": int(age) if age is not None else None,
                "voter_status": status,
                "is_confirmation": status.upper() == "CONFIRMATION",
            }
        )

    return jsonify({"count": len(voters), "max": MAX_RESULTS, "voters": voters})


@app.route("/api/voter/<voter_id>")
def voter_detail(voter_id: str):
    voter_id = voter_id.strip()
    if not voter_id:
        return jsonify({"error": "Missing voter ID."}), 400

    election_sql = ", ".join(get_election_columns())
    sql = f"""
        SELECT SOS_VOTERID, FIRST_NAME, MIDDLE_NAME, LAST_NAME, SUFFIX,
               RESIDENTIAL_ADDRESS1, RESIDENTIAL_SECONDARY_ADDR,
               RESIDENTIAL_CITY, RESIDENTIAL_STATE, RESIDENTIAL_ZIP,
               county_name, PARTY_AFFILIATION, VOTER_STATUS, DATE_OF_BIRTH,
               REGISTRATION_DATE, lastvote, PRECINCT_NAME,
               CONGRESSIONAL_DISTRICT, STATE_REPRESENTATIVE_DISTRICT,
               STATE_SENATE_DISTRICT, {election_sql}
        FROM voters
        WHERE SOS_VOTERID = %s
        LIMIT 1
    """

    try:
        conn = pymysql.connect(**mysql_params())
    except pymysql.err.OperationalError as exc:
        return jsonify({"error": f"Database connection failed: {exc}"}), 503

    try:
        with conn.cursor() as cur:
            cur.execute(sql, [voter_id])
            row = cur.fetchone()
    finally:
        conn.close()

    if not row:
        return jsonify({"error": "Voter not found."}), 404

    try:
        record_detail_view()
    except OSError:
        app.logger.exception("Failed to record detail view analytics")

    return jsonify(serialize_voter_detail(row))


if __name__ == "__main__":
    app.run(
        host=os.environ.get("HOST", "0.0.0.0"),
        port=int(os.environ.get("PORT", "5000")),
        debug=os.environ.get("FLASK_DEBUG", "").lower() in ("1", "true"),
        threaded=True,
    )
