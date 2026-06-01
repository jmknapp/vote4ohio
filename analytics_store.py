"""SQLite store for daily Vote4Ohio usage metrics."""

from __future__ import annotations

import os
import sqlite3
from datetime import date, timedelta
from pathlib import Path
from typing import Any

DEFAULT_DB = Path(__file__).resolve().parent / "data" / "search_analytics.db"


def db_path() -> Path:
    raw = os.environ.get("ANALYTICS_DB_PATH", "")
    return Path(raw) if raw else DEFAULT_DB


def connect() -> sqlite3.Connection:
    path = db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    with connect() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS search_daily (
                day TEXT PRIMARY KEY,
                count INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS detail_daily (
                day TEXT PRIMARY KEY,
                count INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        conn.commit()


def _increment_daily(table: str, day: date | None = None) -> None:
    day = day or date.today()
    key = day.isoformat()
    with connect() as conn:
        conn.execute(
            f"""
            INSERT INTO {table} (day, count) VALUES (?, 1)
            ON CONFLICT(day) DO UPDATE SET count = count + 1
            """,
            (key,),
        )
        conn.commit()


def record_search(day: date | None = None) -> None:
    _increment_daily("search_daily", day)


def record_detail_view(day: date | None = None) -> None:
    _increment_daily("detail_daily", day)


def _daily_counts(table: str, days: int = 14, end: date | None = None) -> list[dict[str, Any]]:
    if days < 1:
        days = 14
    end = end or date.today()
    start = end - timedelta(days=days - 1)

    with connect() as conn:
        rows = conn.execute(
            f"""
            SELECT day, count FROM {table}
            WHERE day >= ? AND day <= ?
            ORDER BY day
            """,
            (start.isoformat(), end.isoformat()),
        ).fetchall()

    by_day = {row["day"]: int(row["count"]) for row in rows}
    result: list[dict[str, Any]] = []
    cursor = start
    while cursor <= end:
        key = cursor.isoformat()
        result.append(
            {
                "date": key,
                "label": cursor.strftime("%b %-d") if os.name != "nt" else cursor.strftime("%b %d").replace(" 0", " "),
                "count": by_day.get(key, 0),
            }
        )
        cursor += timedelta(days=1)
    return result


def daily_search_counts(days: int = 14, end: date | None = None) -> list[dict[str, Any]]:
    return _daily_counts("search_daily", days, end)


def daily_detail_counts(days: int = 14, end: date | None = None) -> list[dict[str, Any]]:
    return _daily_counts("detail_daily", days, end)


def daily_counts(days: int = 14, end: date | None = None) -> list[dict[str, Any]]:
    """Backward-compatible alias for search counts."""
    return daily_search_counts(days, end)
