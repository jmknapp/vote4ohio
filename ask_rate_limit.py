"""Per-IP rate limiting for public Ask (beta) API."""

from __future__ import annotations

import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

DEFAULT_DB = Path(__file__).resolve().parent / "data" / "ask_rate_limit.db"


def db_path() -> Path:
    raw = os.environ.get("ASK_RATE_DB_PATH", "")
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
            CREATE TABLE IF NOT EXISTS ask_hourly (
                ip TEXT NOT NULL,
                hour TEXT NOT NULL,
                count INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (ip, hour)
            )
            """
        )
        conn.commit()


def max_per_hour() -> int:
    return max(1, int(os.environ.get("ASK_RATE_LIMIT_PER_HOUR", "100")))


def check_and_record(ip: str) -> tuple[bool, dict[str, Any]]:
    """Return (allowed, info). Increments counter when allowed."""
    init_db()
    hour = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H")
    limit = max_per_hour()
    with connect() as conn:
        row = conn.execute(
            "SELECT count FROM ask_hourly WHERE ip = ? AND hour = ?",
            (ip, hour),
        ).fetchone()
        current = int(row["count"]) if row else 0
        if current >= limit:
            return False, {
                "limit": limit,
                "remaining": 0,
                "reset_hour": hour,
            }
        conn.execute(
            """
            INSERT INTO ask_hourly (ip, hour, count) VALUES (?, ?, 1)
            ON CONFLICT(ip, hour) DO UPDATE SET count = count + 1
            """,
            (ip, hour),
        )
        conn.commit()
        remaining = limit - current - 1
        return True, {
            "limit": limit,
            "remaining": remaining,
            "reset_hour": hour,
        }
