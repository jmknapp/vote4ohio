"""Natural-language → SQL via local Ollama (SQLCoder) for vote4ohio Ask beta."""

from __future__ import annotations

import math
import os
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime
from decimal import Decimal
from functools import lru_cache
from typing import Any

import pymysql
import requests

ELECTION_COLUMN_RE = re.compile(r"^(PRIMARY|GENERAL|SPECIAL)_\d{8}$")

FORBIDDEN_SQL = re.compile(
    r"\b("
    r"INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|TRUNCATE|REPLACE|"
    r"GRANT|REVOKE|CALL|LOAD|INTO|OUTFILE|DUMPFILE|LOCK|UNLOCK|"
    r"EXEC|EXECUTE|PREPARE|HANDLER|PROCEDURE"
    r")\b",
    re.I,
)

_MYSQL_TYPE_MAP = {
    "varchar": "VARCHAR(255)",
    # SQLCoder 7b returns empty output with char(1)-style DDL; use VARCHAR instead.
    "char": "VARCHAR(8)",
    "text": "TEXT",
    "int": "INT",
    "bigint": "BIGINT",
    "tinyint": "TINYINT",
    "smallint": "SMALLINT",
    "datetime": "DATETIME",
    "date": "DATE",
    "decimal": "DECIMAL(10,2)",
    "float": "FLOAT",
    "double": "DOUBLE",
}

_MONTHS: dict[str, int] = {
    "january": 1,
    "jan": 1,
    "february": 2,
    "feb": 2,
    "march": 3,
    "mar": 3,
    "april": 4,
    "apr": 4,
    "may": 5,
    "june": 6,
    "jun": 6,
    "july": 7,
    "jul": 7,
    "august": 8,
    "aug": 8,
    "september": 9,
    "sep": 9,
    "sept": 9,
    "october": 10,
    "oct": 10,
    "november": 11,
    "nov": 11,
    "december": 12,
    "dec": 12,
}

_ELECTION_TYPE_WORDS: dict[str, str] = {
    "primary": "PRIMARY",
    "general": "GENERAL",
    "special": "SPECIAL",
}

_VOTER_LIST_COLUMNS = (
    "SOS_VOTERID, FIRST_NAME, LAST_NAME, RESIDENTIAL_ADDRESS1, "
    "RESIDENTIAL_CITY, county_name, VOTER_STATUS, PARTY_AFFILIATION"
)


def ollama_url() -> str:
    return os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434/api/generate")


def ollama_model() -> str:
    return os.environ.get("OLLAMA_MODEL", "sqlcoder:7b")


def ask_max_rows() -> int:
    return max(1, min(500, int(os.environ.get("ASK_BETA_MAX_ROWS", "50"))))


def ask_max_question_len() -> int:
    return max(50, int(os.environ.get("ASK_BETA_MAX_QUESTION_LEN", "1500")))


def ask_query_timeout_ms() -> int:
    return max(1000, int(os.environ.get("ASK_BETA_QUERY_TIMEOUT_MS", "30000")))


def public_ask_enabled() -> bool:
    return os.environ.get("ASK_PUBLIC_ENABLED", "true").lower() in ("1", "true", "yes")


def _mysql_type(col_type: str) -> str:
    base = (col_type or "varchar").split("(", 1)[0].strip().lower()
    return _MYSQL_TYPE_MAP.get(base, "VARCHAR(255)")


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


def use_full_schema() -> bool:
    return os.environ.get("ASK_BETA_FULL_SCHEMA", "true").lower() in ("1", "true", "yes")


@lru_cache(maxsize=1)
def voters_schema_ddl() -> str:
    """DDL for the SQLCoder prompt (all voters columns when full schema is enabled)."""
    ordered = _column_types_ordered()
    parts: list[str] = []
    for name, col_type in ordered:
        parts.append(f"  {name} {_mysql_type(col_type)}")

    lines = [
        "CREATE TABLE voters (",
        ",\n".join(parts),
        ");",
        election_schema_notes(),
    ]
    return "\n".join(lines)


@lru_cache(maxsize=1)
def election_column_names() -> frozenset[str]:
    return frozenset(
        name for name, _ in _column_types_ordered() if ELECTION_COLUMN_RE.match(name)
    )


def decode_election_column(column: str) -> str:
    """PRIMARY_05052026 -> 'May 5, 2026 primary'."""
    match = ELECTION_COLUMN_RE.match(column)
    if not match:
        return column
    kind = column.split("_", 1)[0].lower()
    mmddyyyy = column.split("_", 1)[1]
    month = int(mmddyyyy[0:2])
    day = int(mmddyyyy[2:4])
    year = int(mmddyyyy[4:8])
    d = date(year, month, day)
    when = f"{d.strftime('%B')} {d.day}, {d.year}"
    return f"{when} {kind}"


def election_schema_notes() -> str:
    """Human-readable election column guide for the LLM prompt."""
    cols = sorted(election_column_names())
    recent = cols[-12:] if len(cols) > 12 else cols
    decoded = [f"  - {c} = {decode_election_column(c)}" for c in recent]
    return "\n".join(
        [
            "-- Election columns: PRIMARY_MMDDYYYY, GENERAL_MMDDYYYY, SPECIAL_MMDDYYYY.",
            "-- Non-empty value means the voter cast a ballot in that election; '' means did not vote.",
            "-- Primary ballot party codes: D=Democratic, R=Republican, L=Libertarian, G=Green, X=unaffiliated.",
            "-- Recent examples:",
            *decoded,
        ]
    )


def _election_column_name(kind: str, month: int, day: int, year: int) -> str:
    return f"{kind}_{month:02d}{day:02d}{year}"


def _normalize_election_question(text: str) -> str:
    """Strip punctuation after month abbreviations (Nov. 5 -> Nov 5)."""
    lower = text.lower()
    lower = re.sub(
        r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)\.",
        r"\1",
        lower,
    )
    return lower


def parse_election_from_question(question: str) -> tuple[str, str] | None:
    """
    Map a natural-language election question to (column_name, label).
    Returns None if the question does not describe a dated primary/general/special election.
    """
    text = question.strip()
    lower = _normalize_election_question(text)
    if not re.search(r"\b(primary|general|special)\b", lower):
        return None
    if not re.search(
        r"\b(voted|vote|voters|ballot|turnout|participat|cast|list|show)\b", lower
    ):
        return None

    kind_word = None
    for word, kind in _ELECTION_TYPE_WORDS.items():
        if re.search(rf"\b{word}\b", lower):
            kind_word = kind
            break
    if not kind_word:
        return None

    date_match = re.search(
        r"\b("
        r"january|february|march|april|may|june|july|august|september|october|november|december|"
        r"jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec"
        r")\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(20\d{2})\b",
        lower,
    )
    if not date_match:
        # Numeric date: 11/5/2024 or 11-5-2024
        numeric = re.search(r"\b(\d{1,2})[/-](\d{1,2})[/-](20\d{2})\b", lower)
        if numeric:
            month, day, year = int(numeric.group(1)), int(numeric.group(2)), int(numeric.group(3))
        else:
            return None
    else:
        month = _MONTHS.get(date_match.group(1))
        if not month:
            return None
        day = int(date_match.group(2))
        year = int(date_match.group(3))
    try:
        date(year, month, day)
    except ValueError as exc:
        raise ValueError(f"Invalid election date in question: {month}/{day}/{year}.") from exc

    column = _election_column_name(kind_word, month, day, year)
    known = election_column_names()
    if column not in known:
        same_kind = sorted(c for c in known if c.startswith(kind_word + "_"))
        hint = ", ".join(same_kind[-5:]) if same_kind else "(none found)"
        raise ValueError(
            f"No election column {column} in the database. "
            f"Recent {kind_word.lower()} columns: {hint}."
        )
    return column, decode_election_column(column)


def _ballot_word_to_code(word: str) -> str | None:
    w = word.lower()
    if w in ("democratic", "democrat"):
        return "D"
    if w in ("republican", "gop"):
        return "R"
    if w in ("libertarian",):
        return "L"
    if w in ("green",):
        return "G"
    if w in ("unaffiliated", "independent"):
        return "X"
    return None


def parse_registration_party_from_question(question: str) -> str | None:
    """PARTY_AFFILIATION filter (registration), not primary ballot choice."""
    lower = question.lower()
    if re.search(
        r"\brepublican(?:\s|-)?affiliated\b|\baffiliated\s+republicans?\b|\bregistered\s+republicans?\b",
        lower,
    ):
        return "R"
    if re.search(
        r"\bdemocrat(?:ic)?(?:\s|-)?affiliated\b|\baffiliated\s+democrats?\b|\bregistered\s+democrats?\b",
        lower,
    ):
        return "D"
    if re.search(r"\blibertarian(?:\s|-)?affiliated\b|\baffiliated\s+libertarians?\b", lower):
        return "L"
    if re.search(r"\bgreen(?:\s|-)?affiliated\b|\baffiliated\s+greens?\b", lower):
        return "G"
    if re.search(r"\bunaffiliated\s+(?:voters?|registrants?)\b", lower):
        return "U"
    return None


def parse_party_ballot_from_question(question: str) -> str | None:
    """Ballot party code in the election column (D, R, L, G, X)."""
    lower = question.lower()
    voted = re.search(
        r"\bvoted\s+(democratic|democrat|republican|libertarian|green|unaffiliated|independent)\b",
        lower,
    )
    if voted:
        return _ballot_word_to_code(voted.group(1))
    ballot = re.search(
        r"\b(democratic|democrat|republican|libertarian|green|unaffiliated|independent)\s+ballot\b",
        lower,
    )
    if ballot:
        return _ballot_word_to_code(ballot.group(1))
    # Single-party election question without "affiliated" (registration) qualifier.
    if parse_registration_party_from_question(question):
        return None
    if re.search(r"\bdemocratic\b|\bdemocrats?\b", lower):
        return "D"
    if re.search(r"\brepublicans?\b|\bgop\b", lower):
        return "R"
    if re.search(r"\blibertarians?\b", lower):
        return "L"
    if re.search(r"\bgreen(?:\s+party)?\b", lower):
        return "G"
    if re.search(r"\bunaffiliated\b|\bindependents?\b", lower):
        return "X"
    return None


def parse_trailing_location(question: str) -> tuple[str | None, str | None]:
    """City or county from a trailing 'in Lithopolis' / 'in Franklin County'."""
    m = re.search(
        r"\bin\s+([A-Za-z][A-Za-z\s'\-\.]+?)\s*\??\s*$",
        question.strip(),
        re.I,
    )
    if not m:
        return None, None
    location = m.group(1).strip()
    if re.search(r"\b(primary|general|special|election|may|nov|jan|feb|mar|apr|jun|jul|aug|sep|oct|dec)\b", location, re.I):
        return None, None
    if re.search(r"\bcounty\b", location, re.I):
        county = re.sub(r"\s+county\s*$", "", location, flags=re.I).strip()
        return None, county
    return location, None


def _location_clauses(city: str | None, county: str | None) -> list[str]:
    clauses: list[str] = []
    if city:
        clauses.append(f"RESIDENTIAL_CITY = '{_escape_literal(city.upper())}'")
    if county:
        clauses.append(f"county_name = '{_escape_literal(county.title())}'")
    return clauses


def _registration_clause(registration_party: str | None) -> str | None:
    if registration_party in {"D", "R", "L", "G", "U"}:
        return f"PARTY_AFFILIATION = '{registration_party}'"
    return None


def election_party_count_sql(
    column: str,
    party: str,
    *,
    registration_party: str | None = None,
    city: str | None = None,
    county: str | None = None,
) -> str:
    if party not in {"D", "R", "L", "G", "X"}:
        raise ValueError(f"Invalid party ballot code: {party}")
    if not ELECTION_COLUMN_RE.match(column):
        raise ValueError(f"Invalid election column: {column}")
    clauses = [f"{column} = '{party}'"]
    reg = _registration_clause(registration_party)
    if reg:
        clauses.append(reg)
    clauses.extend(_location_clauses(city, county))
    return (
        f"SELECT COUNT(*) AS voter_count FROM voters "
        f"WHERE {' AND '.join(clauses)}"
    )


def election_party_list_sql(
    column: str,
    party: str,
    *,
    registration_party: str | None = None,
    city: str | None = None,
    county: str | None = None,
    limit: int | None = None,
) -> str:
    if party not in {"D", "R", "L", "G", "X"}:
        raise ValueError(f"Invalid party ballot code: {party}")
    if not ELECTION_COLUMN_RE.match(column):
        raise ValueError(f"Invalid election column: {column}")
    row_limit = limit if limit is not None else ask_max_rows()
    clauses = [f"{column} = '{party}'"]
    reg = _registration_clause(registration_party)
    if reg:
        clauses.append(reg)
    clauses.extend(_location_clauses(city, county))
    return (
        f"SELECT {_VOTER_LIST_COLUMNS}, {column} AS election_ballot FROM voters "
        f"WHERE {' AND '.join(clauses)} "
        f"ORDER BY LAST_NAME, FIRST_NAME LIMIT {row_limit}"
    )


def election_query_sql(question: str) -> str | None:
    """Count or list voters for an election, optionally by ballot party and location."""
    election = parse_election_from_question(question)
    if not election:
        return None
    column, _label = election
    ballot = parse_party_ballot_from_question(question)
    registration = parse_registration_party_from_question(question)
    city, county = parse_trailing_location(question)
    is_list = bool(re.search(r"\b(list|show)\b", question, re.I))

    if ballot and is_list:
        return election_party_list_sql(
            column, ballot, registration_party=registration, city=city, county=county
        )
    if ballot:
        return election_party_count_sql(
            column, ballot, registration_party=registration, city=city, county=county
        )
    return election_participation_sql(column)


def election_participation_sql(column: str) -> str:
    if not ELECTION_COLUMN_RE.match(column):
        raise ValueError(f"Invalid election column: {column}")
    return (
        f"SELECT COUNT(*) AS voters_who_voted FROM voters "
        f"WHERE {column} IS NOT NULL AND {column} != ''"
    )


@lru_cache(maxsize=1)
def _column_types_ordered() -> list[tuple[str, str]]:
    conn = pymysql.connect(**mysql_params())
    try:
        with conn.cursor() as cur:
            cur.execute("SHOW COLUMNS FROM voters")
            rows = cur.fetchall()
    finally:
        conn.close()

    pairs = [(row["Field"], row["Type"]) for row in rows]
    if use_full_schema():
        return pairs

    # Compact fallback: non-election columns + a few recent election examples.
    election = [p for p in pairs if ELECTION_COLUMN_RE.match(p[0])]
    non_election = [p for p in pairs if not ELECTION_COLUMN_RE.match(p[0])]
    sample_n = max(0, int(os.environ.get("ASK_BETA_SAMPLE_ELECTION_COLUMNS", "4")))
    return non_election + election[-sample_n:]


def _escape_literal(value: str) -> str:
    return value.replace("\\", "\\\\").replace("'", "''")


def _like_pattern(text: str) -> str:
    """Build a MySQL LIKE pattern from free text (words joined with %)."""
    parts = [p for p in re.split(r"\s+", text.strip()) if p]
    if not parts:
        return "'%%'"
    inner = "%".join(_escape_literal(p) for p in parts)
    return f"'%{inner}%'"


def parse_age_from_question(question: str) -> int | None:
    """Age in whole years, matching the main search (365.25-day year)."""
    q = question.strip()
    for pattern in (
        r"\bvoters?\s+age(?:d)?\s+(\d{1,3})\b",
        r"\bage\s+(\d{1,3})\b",
        r"\b(\d{1,3})\s+years?\s+old\b",
    ):
        m = re.search(pattern, q, re.I)
        if m:
            age = int(m.group(1))
            if 18 <= age <= 120:
                return age
    return None


def age_dob_where_clause(age: int) -> str:
    """Sargable DATE_OF_BIRTH filter equivalent to FLOOR(DATEDIFF/365.25) = age."""
    d_min = math.ceil(age * 365.25)
    d_max = math.floor((age + 1) * 365.25 - 1e-9)
    return (
        f"DATE_OF_BIRTH <= DATE_SUB(CURRENT_DATE(), INTERVAL {d_min} DAY) "
        f"AND DATE_OF_BIRTH >= DATE_SUB(CURRENT_DATE(), INTERVAL {d_max} DAY)"
    )


def pattern_age_party_breakdown_sql(question: str) -> str | None:
    """Party affiliation counts for voters of a given age (optionally by city/county)."""
    q = question.strip()
    if not re.search(
        r"\bparty affiliation breakdown\b|"
        r"\bbreakdown\b.*\bparty affiliation\b|"
        r"\bparty affiliation\b.*\bbreakdown\b",
        q,
        re.I,
    ):
        return None
    age = parse_age_from_question(q)
    if age is None:
        return None

    age_clause = age_dob_where_clause(age)
    clauses = [age_clause]
    if not re.search(r"\bstatewide\b|\bacross\s+ohio\b", q, re.I):
        city, county = parse_trailing_location(q)
        clauses.extend(_location_clauses(city, county))

    where = " AND ".join(clauses)
    return (
        "SELECT COALESCE(NULLIF(PARTY_AFFILIATION, ''), 'U') AS PARTY_AFFILIATION, "
        f"COUNT(*) AS voter_count FROM voters WHERE {where} "
        "GROUP BY COALESCE(NULLIF(PARTY_AFFILIATION, ''), 'U') "
        "ORDER BY voter_count DESC"
    )


def parse_first_name_from_question(question: str) -> str | None:
    """First name from 'first name Jessica' or 'named Jessica' (not full name)."""
    q = question.strip()
    m = re.search(
        r"\bfirst name\s+([A-Za-z][A-Za-z'\-]+)\b",
        q,
        re.I,
    )
    if m:
        return m.group(1)
    m = re.search(
        r"\bvoters?\s+named\s+([A-Za-z][A-Za-z'\-]+)\b(?!\s+[A-Za-z])",
        q,
        re.I,
    )
    if m:
        return m.group(1)
    return None


def parse_dr_party_pair_from_question(question: str) -> tuple[str, str] | None:
    """Two-letter party codes when question says D or R (affiliation)."""
    q = question.strip()
    if re.search(
        r"\b(?:either\s+)?D\s+or\s+R\b|\bD\s*/\s*R\b|"
        r"\bdemocrat(?:ic)?\s+or\s+republican\b",
        q,
        re.I,
    ):
        return "D", "R"
    m = re.search(
        r"\b(?:either\s+)?([DRU])\s+or\s+([DRU])\b.*\baffiliat",
        q,
        re.I,
    )
    if m:
        return m.group(1).upper(), m.group(2).upper()
    return None


def pattern_first_name_party_fraction_sql(question: str) -> str | None:
    """Fraction of one party within a first-name subset (e.g. Jessica, D among D|R)."""
    q = question.strip()
    if not re.search(
        r"\bfraction\b|\bpercent(?:age)?\b|\bproportion\b|\bshare\b|\bwhat\s+%\b",
        q,
        re.I,
    ):
        return None
    first = parse_first_name_from_question(q)
    parties = parse_dr_party_pair_from_question(q)
    if not first or not parties:
        return None
    if parse_election_from_question(q):
        return None

    p1, p2 = parties
    if not re.search(
        r"\b(?:are\s+)?D\s+affiliat|\bfraction\b.*\bD\b|\bD\s+among\b|"
        r"\bdemocrat(?:ic)?\s+affiliat",
        q,
        re.I,
    ):
        return None

    first_lit = _escape_literal(first.upper())
    return (
        "SELECT "
        f"SUM(PARTY_AFFILIATION = '{p1}') AS democratic_count, "
        f"SUM(PARTY_AFFILIATION = '{p2}') AS republican_count, "
        "COUNT(*) AS total_in_subset, "
        f"ROUND(SUM(PARTY_AFFILIATION = '{p1}') / COUNT(*), 4) AS fraction_democratic "
        "FROM voters "
        f"WHERE FIRST_NAME = '{first_lit}' "
        f"AND PARTY_AFFILIATION IN ('{p1}', '{p2}')"
    )


def pattern_location_count_sql(question: str) -> str | None:
    """How many voters live in {city} or {county} County."""
    q = question.strip()
    if not re.search(r"\bhow many\b", q, re.I) or not re.search(r"\bvoters?\b", q, re.I):
        return None

    m = re.search(
        r"\bhow many\b.*?\bvoters?\b.*?"
        r"(?:\b(?:live|living|resid(?:e|ing)?|are registered|registered)\s+in|\bin)\s+"
        r"([A-Za-z][A-Za-z\s'\-\.]+?)\s*\??\s*$",
        q,
        re.I,
    )
    if not m:
        return None

    location = m.group(1).strip()
    if re.search(r"\b(the table|table|election)\b", location, re.I):
        return None
    if parse_election_from_question(q):
        return None

    if re.search(r"\bcounty\b", location, re.I):
        county = re.sub(r"\s+county\s*$", "", location, flags=re.I).strip()
        county = _escape_literal(county.title())
        return (
            f"SELECT COUNT(*) AS voter_count FROM voters "
            f"WHERE county_name = '{county}'"
        )

    city = _escape_literal(location.upper())
    return (
        f"SELECT COUNT(*) AS voter_count FROM voters "
        f"WHERE RESIDENTIAL_CITY = '{city}'"
    )


def pattern_sql_for_question(question: str) -> str | None:
    """Hand-tuned SQL for question shapes SQLCoder often mishandles."""
    q = question.strip()
    election_sql = election_query_sql(q)
    if election_sql:
        return election_sql

    location_count = pattern_location_count_sql(q)
    if location_count:
        return location_count

    age_party = pattern_age_party_breakdown_sql(q)
    if age_party:
        return age_party

    name_fraction = pattern_first_name_party_fraction_sql(q)
    if name_fraction:
        return name_fraction

    m = re.search(
        r"(?:is there|are there|any|find|look for)\s+(?:a\s+)?voters?\s+named\s+"
        r"([A-Za-z][A-Za-z'\-]*)\s+(?:on|at|living on|from)\s+(.+?)\s+in\s+"
        r"([A-Za-z][A-Za-z\s'\-]+?)\s*\??\s*$",
        q,
        re.I,
    )
    if m:
        first = _escape_literal(m.group(1))
        street = m.group(2).strip()
        city = _escape_literal(m.group(3).strip())
        return (
            "SELECT SOS_VOTERID, FIRST_NAME, LAST_NAME, RESIDENTIAL_ADDRESS1, "
            "RESIDENTIAL_CITY, VOTER_STATUS FROM voters WHERE "
            f"FIRST_NAME LIKE '%{first}%' AND RESIDENTIAL_ADDRESS1 LIKE {_like_pattern(street)} "
            f"AND RESIDENTIAL_CITY = '{city.upper()}' LIMIT 5"
        )
    return None


def rephrase_question_for_model(question: str) -> str | None:
    """Alternate phrasing when SQLCoder often returns empty output."""
    q = question.strip()
    lower = q.lower()
    if re.search(r"\bhow many\b", lower) and re.search(r"\bvoters?\b", lower):
        if "row" not in lower and (
            re.search(r"\b(the table|in the table)\b", lower)
            or re.match(r"^how many voters?\s*\??\s*$", lower)
        ):
            return "How many rows are in the voters table?"
    election = parse_election_from_question(q)
    if election:
        column, label = election
        return (
            f"Count voters who voted in the {label} using column {column} "
            f"(non-empty {column} means voted)."
        )
    if re.search(r"\b(is there|are there)\b", lower) and re.search(
        r"\bnamed\b", lower
    ):
        return (
            "Count voters matching the given first name, street (RESIDENTIAL_ADDRESS1), "
            f"and city (RESIDENTIAL_CITY). Original question: {q}"
        )
    return None


def build_prompt(question: str, ddl: str) -> str:
    q = question.strip()
    return f"""### Task
Generate a SQL query to answer [QUESTION]{q}[/QUESTION]

### Instructions
- Use only the `voters` table and columns in the schema below.
- The database is **MySQL**. Use `LIKE` for pattern matching (not `ILIKE`). Use `=` comparisons.
- Use exact column names from the schema (e.g. VOTER_STATUS, county_name, RESIDENTIAL_CITY, RESIDENTIAL_ADDRESS1).
- Return a single MySQL SELECT statement.
- Prefer aggregates (COUNT, GROUP BY) when the question asks for totals or rankings.
- If you cannot answer from the schema, return: SELECT 'I do not know' AS message;

### Column value notes
- county_name is the Ohio **county** name only, e.g. 'Franklin' not 'Franklin County'. Cities use RESIDENTIAL_CITY (often uppercase, e.g. 'COLUMBUS').
- Street address search: RESIDENTIAL_ADDRESS1 LIKE '%pattern%' (spaces in text may match as %).
- VOTER_STATUS is typically 'ACTIVE' or 'CONFIRMATION' (not 'A').
- PARTY_AFFILIATION is one letter: 'D', 'R', 'U', etc.
- Election turnout: use the PRIMARY_MMDDYYYY / GENERAL_MMDDYYYY / SPECIAL_MMDDYYYY column for that election date.
  Count voters where that column IS NOT NULL AND != '' (values D, R, L, G, X mean voted; '' means did not vote).
  For a specific ballot party in a primary, filter that column = 'D', 'R', 'L', 'G', or 'X'.
  PARTY_AFFILIATION is registration (D/R/L/G/U); it may differ from the primary ballot column.

### Database Schema
The query will run on a database with the following schema:
{ddl}

### Answer
Given the database schema, here is the SQL query that answers [QUESTION]{q}[/QUESTION]
[SQL]"""


def generate_sql(prompt: str) -> str:
    r = requests.post(
        ollama_url(),
        json={
            "model": ollama_model(),
            "prompt": prompt,
            "stream": False,
            "options": {
                "temperature": 0,
                "num_predict": 512,
                "stop": ["[/SQL]"],
            },
        },
        timeout=int(os.environ.get("ASK_OLLAMA_TIMEOUT_SEC", "120")),
    )
    r.raise_for_status()
    data = r.json()
    return (data.get("response") or "").strip()


def extract_sql(text: str) -> str:
    text = text.strip()
    if not text:
        raise ValueError(
            "Could not generate SQL for that question. "
            "Try being more specific, e.g. “How many rows are in the voters table?” "
            "or “How many active voters are in Franklin County?”"
        )
    fence = re.search(r"```(?:sql)?\s*(.*?)```", text, re.I | re.S)
    if fence:
        text = fence.group(1).strip()
    match = re.search(r"\bSELECT\b", text, re.I)
    if match:
        text = text[match.start() :]
    text = text.split(";")[0].strip()
    text = re.sub(r"\[/?SQL\]", "", text, flags=re.I)
    text = re.sub(r"</?sql>", "", text, flags=re.I).strip()
    return text


def normalize_generated_sql(sql: str) -> str:
    """Fix common SQLCoder mistakes before validation."""
    sql = re.sub(r"\[/?SQL\]", "", sql, flags=re.I)
    sql = re.sub(r"</?sql>", "", sql, flags=re.I).strip()
    sql = re.sub(r"\s+NULLS\s+FIRST", "", sql, flags=re.I)
    sql = re.sub(r"\s+NULLS\s+LAST", "", sql, flags=re.I)
    fixes = (
        (r"\bvoter_status\b", "VOTER_STATUS"),
        (r"\bparty_affiliation\b", "PARTY_AFFILIATION"),
        (r"\bfirst_name\b", "FIRST_NAME"),
        (r"\blast_name\b", "LAST_NAME"),
        (r"\bdate_of_birth\b", "DATE_OF_BIRTH"),
        (r"\bregistration_date\b", "REGISTRATION_DATE"),
        (r"\bresidential_city\b", "RESIDENTIAL_CITY"),
        (r"\bresidential_zip\b", "RESIDENTIAL_ZIP"),
        (r"\bresidential_address1\b", "RESIDENTIAL_ADDRESS1"),
        (r"\bresidential_address2\b", "RESIDENTIAL_SECONDARY_ADDR"),
    )
    for pattern, replacement in fixes:
        sql = re.sub(pattern, replacement, sql, flags=re.I)
    # PostgreSQL-isms → MySQL
    sql = re.sub(r"\b([A-Za-z_][\w]*)\s+ilike\s+", r"\1 LIKE ", sql, flags=re.I)
    sql = re.sub(r"\bILIKE\b", "LIKE", sql, flags=re.I)
    # Major cities sometimes wrongly filtered on county_name
    for city in (
        "Columbus",
        "Cleveland",
        "Cincinnati",
        "Toledo",
        "Akron",
        "Dayton",
        "Dublin",
        "Westerville",
    ):
        sql = re.sub(
            rf"\bcounty_name\s*=\s*'{city}'\b",
            f"RESIDENTIAL_CITY = '{city.upper()}'",
            sql,
            flags=re.I,
        )
    sql = re.sub(
        r"\bVOTER_STATUS\s*=\s*'A'\b",
        "VOTER_STATUS = 'ACTIVE'",
        sql,
        flags=re.I,
    )
    sql = re.sub(
        r"\bVOTER_STATUS\s*=\s*'active'\b",
        "VOTER_STATUS = 'ACTIVE'",
        sql,
        flags=re.I,
    )
    sql = re.sub(
        r"\bcounty_name\s*=\s*'([^']+)\s+County'\b",
        r"county_name = '\1'",
        sql,
        flags=re.I,
    )
    # Model often puts a street name in LAST_NAME
    street_in_last = re.search(
        r"\bLAST_NAME\s+LIKE\s+('(?:%[^']*(?:rd|road|st|street|ave|avenue|dr|drive|ln|lane)[^']*)')",
        sql,
        re.I,
    )
    if street_in_last and "RESIDENTIAL_ADDRESS1" not in sql.upper():
        pat = street_in_last.group(1)
        sql = re.sub(r"\s+AND\s+LAST_NAME\s+LIKE\s+'[^']+'", "", sql, count=1, flags=re.I)
        sql = re.sub(
            r"\bWHERE\b",
            f"WHERE RESIDENTIAL_ADDRESS1 LIKE {pat} AND",
            sql,
            count=1,
            flags=re.I,
        )
    return sql


def validate_sql(sql: str, *, max_rows: int) -> str:
    sql = sql.strip().rstrip(";")
    if not sql:
        raise ValueError("Empty SQL.")
    if ";" in sql:
        raise ValueError("Multiple statements are not allowed.")
    if FORBIDDEN_SQL.search(sql):
        raise ValueError("Only read-only SELECT queries are allowed.")
    if re.search(r"\bilike\b", sql, re.I):
        raise ValueError("Only MySQL syntax is allowed (use LIKE, not ILIKE).")
    if not re.match(r"^\s*SELECT\b", sql, re.I):
        raise ValueError("Query must be a SELECT statement.")
    if re.search(r"\bFOR\s+UPDATE\b", sql, re.I):
        raise ValueError("FOR UPDATE is not allowed.")
    if not re.search(r"\bFROM\s+voters\b", sql, re.I):
        raise ValueError("Query must read from the voters table only.")
    if re.search(r"\bJOIN\b", sql, re.I):
        raise ValueError("JOIN queries are not allowed in the beta.")
    is_scalar_count = bool(
        re.search(r"^\s*SELECT\s+COUNT\s*\(", sql, re.I)
        and not re.search(r"\bGROUP\s+BY\b", sql, re.I)
    )
    if is_scalar_count:
        sql = re.sub(r"\s+LIMIT\s+\d+\s*$", "", sql, flags=re.I)
    elif not re.search(r"\bLIMIT\s+\d+\b", sql, re.I):
        sql = f"{sql} LIMIT {max_rows}"
    else:
        limit_match = re.search(r"\bLIMIT\s+(\d+)\b", sql, re.I)
        if limit_match and int(limit_match.group(1)) > max_rows:
            sql = re.sub(
                r"\bLIMIT\s+\d+\b",
                f"LIMIT {max_rows}",
                sql,
                count=1,
                flags=re.I,
            )
    return sql


def _json_value(value: Any) -> Any:
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value


def serialize_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for row in rows:
        out.append({k: _json_value(v) for k, v in row.items()})
    return out


def parse_minimum_dr_from_question(question: str, *, default: int = 100) -> int:
    """Minimum D+R voters per first name for ranking questions."""
    m = re.search(
        r"\b(?:at least|minimum of?|min\.?)\s+(\d{1,5})\b",
        question,
        re.I,
    )
    if m:
        return max(10, min(10_000, int(m.group(1))))
    return default


def is_top_first_names_d_fraction_question(question: str) -> bool:
    q = question.strip()
    return bool(
        re.search(r"\bfirst names?\b", q, re.I)
        and re.search(r"\b(?:highest|top|greatest|most)\b", q, re.I)
        and re.search(
            r"\bfraction\b|\bpercent(?:age)?\b|\bproportion\b|\bshare\b", q, re.I
        )
        and re.search(
            r"\bD\s+affiliat|\bdemocrat(?:ic)?\s+affiliat", q, re.I
        )
    )


def _first_name_shard_sql(prefix: str, min_dr: int) -> str:
    esc = _escape_literal(prefix)
    return (
        "SELECT FIRST_NAME, "
        "SUM(PARTY_AFFILIATION = 'D') AS democratic_count, "
        "SUM(PARTY_AFFILIATION = 'R') AS republican_count, "
        "COUNT(*) AS total_in_subset, "
        "ROUND(SUM(PARTY_AFFILIATION = 'D') / COUNT(*), 4) AS fraction_democratic "
        "FROM voters "
        f"WHERE FIRST_NAME LIKE '{esc}%' "
        "AND PARTY_AFFILIATION IN ('D', 'R') "
        "AND FIRST_NAME IS NOT NULL AND FIRST_NAME != '' "
        "GROUP BY FIRST_NAME "
        f"HAVING total_in_subset >= {min_dr}"
    )


def _fetch_first_name_shard(prefix: str, min_dr: int, timeout_ms: int) -> list[dict[str, Any]]:
    conn = pymysql.connect(**mysql_params())
    try:
        with conn.cursor() as cur:
            cur.execute(f"SET SESSION MAX_EXECUTION_TIME = {timeout_ms}")
            cur.execute(_first_name_shard_sql(prefix, min_dr))
            return list(cur.fetchall())
    finally:
        conn.close()


def _letter_shard_rows(letter: str, min_dr: int, timeout_ms: int, sub_timeout_ms: int) -> list[dict[str, Any]]:
    try:
        return _fetch_first_name_shard(letter, min_dr, timeout_ms)
    except pymysql.err.OperationalError:
        rows: list[dict[str, Any]] = []
        for suffix in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
            try:
                rows.extend(_fetch_first_name_shard(letter + suffix, min_dr, sub_timeout_ms))
            except pymysql.err.OperationalError:
                continue
        return rows


def answer_top_first_names_d_fraction(question: str) -> dict[str, Any] | None:
    """Rank first names by D share among D+R voters (parallel A–Z shards)."""
    if not is_top_first_names_d_fraction_question(question):
        return None
    if parse_election_from_question(question):
        return None

    q = question.strip()
    min_dr = parse_minimum_dr_from_question(q)
    row_limit = min(ask_max_rows(), 20)
    workers = max(1, min(16, int(os.environ.get("ASK_BETA_RANKING_WORKERS", "8"))))
    shard_timeout_ms = max(
        30_000, int(os.environ.get("ASK_BETA_RANKING_SHARD_TIMEOUT_MS", "90000"))
    )
    sub_timeout_ms = max(15_000, shard_timeout_ms // 2)

    candidates: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [
            pool.submit(_letter_shard_rows, letter, min_dr, shard_timeout_ms, sub_timeout_ms)
            for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
        ]
        for fut in as_completed(futures):
            candidates.extend(serialize_rows(fut.result()))

    candidates.sort(
        key=lambda r: (
            -float(r["fraction_democratic"]),
            -int(r["total_in_subset"]),
            r["FIRST_NAME"],
        )
    )
    rows = candidates[:row_limit]
    sql = (
        f"-- Statewide ranking: fraction Democratic among D+R voters per first name\n"
        f"-- Minimum {min_dr} D+R voters per name; {workers} parallel queries by letter prefix"
    )
    return {
        "question": q,
        "sql": sql,
        "columns": [
            "FIRST_NAME",
            "democratic_count",
            "republican_count",
            "total_in_subset",
            "fraction_democratic",
        ],
        "rows": rows,
        "count": len(rows),
        "max_rows": row_limit,
        "note": (
            f"Among first names with at least {min_dr} voters registered "
            "Democratic or Republican (D+R only)."
        ),
    }


def run_select(sql: str, mysql_params: dict[str, Any]) -> list[dict[str, Any]]:
    conn = pymysql.connect(**mysql_params)
    try:
        with conn.cursor() as cur:
            cur.execute(f"SET SESSION MAX_EXECUTION_TIME = {ask_query_timeout_ms()}")
            cur.execute(sql)
            return list(cur.fetchall())
    finally:
        conn.close()


def answer_question(question: str) -> dict[str, Any]:
    if not public_ask_enabled():
        raise ValueError("Ask beta is currently disabled.")

    q = question.strip()
    if not q:
        raise ValueError("Missing question.")
    if len(q) < 12:
        raise ValueError("Please enter a more specific question (at least 12 characters).")
    if len(q) > ask_max_question_len():
        raise ValueError(f"Question must be at most {ask_max_question_len()} characters.")

    ddl = voters_schema_ddl()

    ranking = answer_top_first_names_d_fraction(q)
    if ranking:
        return ranking

    # Election questions: always use TYPE_MMDDYYYY column (never lastvote).
    election_sql = election_query_sql(q)
    if election_sql:
        sql = validate_sql(
            normalize_generated_sql(election_sql),
            max_rows=ask_max_rows(),
        )
    elif (sql := pattern_sql_for_question(q)):
        sql = validate_sql(normalize_generated_sql(sql), max_rows=ask_max_rows())
    else:
        raw = ""
        candidates = [q, rephrase_question_for_model(q)]
        for candidate in candidates:
            if not candidate:
                continue
            prompt = build_prompt(candidate, ddl)
            for _ in range(3):
                raw = generate_sql(prompt)
                if raw.strip():
                    break
            if raw.strip():
                break

        sql = validate_sql(
            normalize_generated_sql(extract_sql(raw)),
            max_rows=ask_max_rows(),
        )
        # If the LLM ignored election columns, override when we can parse the date.
        election_retry = parse_election_from_question(q)
        if election_retry and "lastvote" in sql.lower():
            override = election_query_sql(q)
            if override:
                sql = validate_sql(
                    normalize_generated_sql(override),
                    max_rows=ask_max_rows(),
                )
    rows = serialize_rows(run_select(sql, mysql_params()))

    return {
        "question": q,
        "sql": sql,
        "columns": list(rows[0].keys()) if rows else [],
        "rows": rows,
        "count": len(rows),
        "max_rows": ask_max_rows(),
    }
