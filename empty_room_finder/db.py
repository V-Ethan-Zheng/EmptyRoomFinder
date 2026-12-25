"""SQLite database schema, connection helpers, and empty-room query logic."""

from __future__ import annotations

import contextlib
import datetime as dt
import re
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

BEIJING_TZ = dt.timezone(dt.timedelta(hours=8))
TIME_RE = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS term_meta (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    term_name TEXT NOT NULL,
    start_date TEXT NOT NULL,
    end_date TEXT NOT NULL,
    weeks INTEGER NOT NULL,
    source_count INTEGER NOT NULL DEFAULT 0,
    imported_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS periods (
    number INTEGER PRIMARY KEY,
    start_time TEXT NOT NULL,
    end_time TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS rooms (
    number TEXT PRIMARY KEY,
    name TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sources (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    file TEXT NOT NULL,
    imported_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS schedules (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    date TEXT NOT NULL,
    room_number TEXT NOT NULL,
    start_time TEXT NOT NULL,
    end_time TEXT NOT NULL,
    source_id INTEGER,
    FOREIGN KEY (room_number) REFERENCES rooms(number) ON DELETE CASCADE,
    FOREIGN KEY (source_id) REFERENCES sources(id) ON DELETE SET NULL,
    UNIQUE (date, room_number, start_time, end_time)
);

CREATE INDEX IF NOT EXISTS idx_schedules_date_room
    ON schedules (date, room_number, start_time);

CREATE TABLE IF NOT EXISTS import_issues (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    file TEXT NOT NULL,
    message TEXT NOT NULL
);
"""


def now_beijing_iso() -> str:
    """Return current Beijing time in ISO-8601 format (seconds precision)."""
    return dt.datetime.now(BEIJING_TZ).isoformat(timespec="seconds")


@contextlib.contextmanager
def get_connection(db_path: Path | str) -> Iterator[sqlite3.Connection]:
    """Open a SQLite connection with foreign keys, transaction management, and auto-close."""
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db(db_path: Path | str) -> Path:
    """Ensure the SQLite database file and schema exist."""
    path = Path(db_path)
    with get_connection(path) as conn:
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.executescript(SCHEMA_SQL)
    return path


def is_initialized(db_path: Path | str) -> bool:
    """Return True if the database exists and contains term metadata."""
    path = Path(db_path)
    if not path.exists():
        return False
    try:
        with get_connection(path) as conn:
            row = conn.execute("SELECT 1 FROM term_meta WHERE id = 1").fetchone()
            return row is not None
    except sqlite3.Error:
        return False


def _natural_room_key(number: str) -> list[Any]:
    return [int(part) if part.isdigit() else part.lower() for part in re.split(r"(\d+)", number)]


def _read_meta(
    conn: sqlite3.Connection, mobile_urls: list[str] | None = None
) -> dict[str, Any]:
    meta_row = conn.execute("SELECT * FROM term_meta WHERE id = 1").fetchone()
    if meta_row is None:
        raise ValueError("数据库尚未初始化课表数据，请先导入课表。")

    periods = [
        {"number": row["number"], "start": row["start_time"], "end": row["end_time"]}
        for row in conn.execute("SELECT number, start_time, end_time FROM periods ORDER BY number")
    ]
    room_count = conn.execute("SELECT COUNT(*) FROM rooms").fetchone()[0]
    sources = [
        {"name": row["name"], "file": row["file"], "imported_at": row["imported_at"]}
        for row in conn.execute("SELECT name, file, imported_at FROM sources ORDER BY id")
    ]
    issues = [
        {"file": row["file"], "message": row["message"]}
        for row in conn.execute("SELECT file, message FROM import_issues ORDER BY id")
    ]

    return {
        "term_name": meta_row["term_name"],
        "start_date": meta_row["start_date"],
        "end_date": meta_row["end_date"],
        "weeks": meta_row["weeks"],
        "periods": periods,
        "room_count": room_count,
        "source_count": meta_row["source_count"],
        "imported_at": meta_row["imported_at"],
        "issues": issues,
        "sources": sources,
        "can_reload": True,
        "mobile_urls": list(mobile_urls) if mobile_urls else [],
    }


def get_meta(db_path: Path | str, mobile_urls: list[str] | None = None) -> dict[str, Any]:
    """Return term metadata, periods, room/source counts, and import diagnostics."""
    with get_connection(db_path) as conn:
        conn.execute("BEGIN")
        return _read_meta(conn, mobile_urls=mobile_urls)


def _parse_iso_date(date_str: str) -> dt.date:
    try:
        return dt.date.fromisoformat(date_str)
    except (TypeError, ValueError) as exc:
        raise ValueError("日期格式无效，请使用 YYYY-MM-DD。") from exc


def _validate_time(value: str, label: str) -> str:
    if not isinstance(value, str) or not TIME_RE.match(value):
        raise ValueError(f"{label}格式无效，请使用 HH:MM。")
    return value


def query_availability(
    db_path: Path | str,
    date_str: str,
    start_time: str,
    end_time: str,
) -> dict[str, Any]:
    """Query all rooms and their availability for [start_time, end_time] on date_str."""
    query_date = _parse_iso_date(date_str)
    start = _validate_time(start_time, "开始时间")
    end = _validate_time(end_time, "离开时间")
    if start >= end:
        raise ValueError("离开时间必须晚于开始时间。")

    with get_connection(db_path) as conn:
        conn.execute("BEGIN")
        meta_row = conn.execute("SELECT start_date, end_date FROM term_meta WHERE id = 1").fetchone()
        if meta_row is None:
            raise ValueError("数据库尚未初始化课表数据，请先导入课表。")

        term_start = _parse_iso_date(meta_row["start_date"])
        term_end = _parse_iso_date(meta_row["end_date"])
        if query_date < term_start or query_date > term_end:
            raise ValueError("请选择学期内的日期。")

        offset = (query_date - term_start).days
        week = offset // 7 + 1
        weekday = offset % 7 + 1

        room_rows = conn.execute("SELECT number, name FROM rooms").fetchall()
        schedule_rows = conn.execute(
            """
            SELECT room_number, start_time, end_time
            FROM schedules
            WHERE date = ?
            ORDER BY room_number, start_time, end_time
            """,
            (date_str,),
        ).fetchall()

    classes_by_room: dict[str, list[dict[str, str]]] = {}
    for row in schedule_rows:
        classes_by_room.setdefault(row["room_number"], []).append(
            {"start": row["start_time"], "end": row["end_time"]}
        )

    rooms_out: list[dict[str, Any]] = []
    for room in sorted(room_rows, key=lambda r: _natural_room_key(r["number"])):
        classes = classes_by_room.get(room["number"], [])
        available = all(lesson["end"] <= start or lesson["start"] >= end for lesson in classes)
        next_class = next((lesson["start"] for lesson in classes if lesson["start"] >= end), None)
        rooms_out.append(
            {
                "number": room["number"],
                "name": room["name"],
                "classes": classes,
                "available": available,
                "next_class": next_class,
            }
        )

    return {
        "date": date_str,
        "start": start,
        "end": end,
        "week": week,
        "weekday": weekday,
        "rooms": rooms_out,
    }


def resolve_week_query(
    db_path: Path | str,
    week: int,
    weekday: int,
    first_period: int,
    last_period: int,
) -> tuple[str, str, str]:
    """Convert (week, weekday, first_period, last_period) into (date, start, end)."""
    if weekday < 1 or weekday > 7:
        raise ValueError("星期必须是 1 到 7 之间的整数。")
    if first_period > last_period:
        raise ValueError("结束节次不能早于起始节次。")

    with get_connection(db_path) as conn:
        conn.execute("BEGIN")
        meta_row = conn.execute("SELECT start_date, weeks FROM term_meta WHERE id = 1").fetchone()
        if meta_row is None:
            raise ValueError("数据库尚未初始化课表数据，请先导入课表。")
        if week < 1 or week > meta_row["weeks"]:
            raise ValueError(f"教学周必须在 1 到 {meta_row['weeks']} 之间。")

        first_row = conn.execute(
            "SELECT start_time FROM periods WHERE number = ?", (first_period,)
        ).fetchone()
        last_row = conn.execute(
            "SELECT end_time FROM periods WHERE number = ?", (last_period,)
        ).fetchone()
        if first_row is None or last_row is None:
            raise ValueError("节次编号不存在，请检查节次配置。")

    term_start = _parse_iso_date(meta_row["start_date"])
    target_date = term_start + dt.timedelta(days=(week - 1) * 7 + (weekday - 1))
    return target_date.isoformat(), first_row["start_time"], last_row["end_time"]


def get_snapshot_payload(db_path: Path | str) -> dict[str, Any]:
    """Read full dataset from SQLite in the window.EMPTY_ROOM_OFFLINE schema."""
    with get_connection(db_path) as conn:
        conn.execute("BEGIN")
        meta = _read_meta(conn)
        meta["can_reload"] = False
        meta["sources"] = []
        meta.pop("mobile_urls", None)

        room_rows = conn.execute("SELECT number, name FROM rooms").fetchall()
        schedule_rows = conn.execute(
            """
            SELECT date, room_number, start_time, end_time
            FROM schedules
            ORDER BY date, room_number, start_time, end_time
            """
        ).fetchall()

    rooms = [
        {"number": row["number"], "name": row["name"]}
        for row in sorted(room_rows, key=lambda r: _natural_room_key(r["number"]))
    ]
    days: dict[str, dict[str, list[dict[str, str]]]] = {}
    for row in schedule_rows:
        day_map = days.setdefault(row["date"], {})
        day_map.setdefault(row["room_number"], []).append(
            {"start": row["start_time"], "end": row["end_time"]}
        )

    return {
        "meta": meta,
        "rooms": rooms,
        "days": days,
        "exported_at": now_beijing_iso(),
    }
