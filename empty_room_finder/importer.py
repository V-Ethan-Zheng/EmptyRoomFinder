"""Importers for offline HTML snapshots, JSON schedules, and CSV schedule files."""

from __future__ import annotations

import csv
import datetime as dt
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import DEFAULT_SOURCES_DIR, FALLBACK_HTML_PATH
from .db import TIME_RE, get_connection, get_meta, init_db, now_beijing_iso

SUPPORTED_EXTENSIONS = {".html", ".htm", ".json", ".csv"}

DEFAULT_PERIODS = [
    {"number": 1, "start": "08:00", "end": "08:45"},
    {"number": 2, "start": "08:50", "end": "09:35"},
    {"number": 3, "start": "10:05", "end": "10:50"},
    {"number": 4, "start": "10:55", "end": "11:40"},
    {"number": 5, "start": "14:00", "end": "14:45"},
    {"number": 6, "start": "14:50", "end": "15:35"},
    {"number": 7, "start": "16:05", "end": "16:50"},
    {"number": 8, "start": "16:55", "end": "17:40"},
    {"number": 9, "start": "18:40", "end": "19:25"},
    {"number": 10, "start": "19:30", "end": "20:15"},
    {"number": 11, "start": "20:25", "end": "21:10"},
    {"number": 12, "start": "21:15", "end": "22:00"},
]


@dataclass
class ParsedSource:
    name: str
    file: str
    imported_at: str
    source_count: int = 1
    meta: dict[str, Any] | None = None
    periods: list[dict[str, Any]] = field(default_factory=list)
    rooms: dict[str, str] = field(default_factory=dict)
    schedules: list[tuple[str, str, str, str]] = field(default_factory=list)


def _validate_slot(date_str: str, room_number: str, start: str, end: str) -> tuple[str, str, str, str]:
    date_clean = date_str.strip()
    room_clean = room_number.strip()
    start_clean = start.strip()
    end_clean = end.strip()
    dt.date.fromisoformat(date_clean)
    if not room_clean:
        raise ValueError("教室编号不能为空")
    if not TIME_RE.match(start_clean) or not TIME_RE.match(end_clean):
        raise ValueError(f"时间格式无效: {start_clean}-{end_clean}")
    if start_clean >= end_clean:
        raise ValueError(f"结束时间必须晚于开始时间: {start_clean}-{end_clean}")
    return date_clean, room_clean, start_clean, end_clean


def _parse_structured_payload(payload: dict[str, Any], path: Path) -> ParsedSource:
    now = now_beijing_iso()
    meta_raw = payload.get("meta") if isinstance(payload.get("meta"), dict) else None
    source_count = 1
    periods: list[dict[str, Any]] = []
    meta_clean: dict[str, Any] | None = None

    if meta_raw:
        if all(key in meta_raw for key in ("term_name", "start_date", "end_date", "weeks")):
            start_d = dt.date.fromisoformat(str(meta_raw["start_date"]))
            end_d = dt.date.fromisoformat(str(meta_raw["end_date"]))
            if end_d < start_d:
                raise ValueError("学期结束日期不能早于开始日期。")
            if isinstance(meta_raw["weeks"], bool):
                raise ValueError("教学周数必须为大于等于 1 的整数。")
            weeks = int(meta_raw["weeks"])
            if weeks < 1:
                raise ValueError("教学周数必须为大于等于 1 的整数。")
            meta_clean = {
                "term_name": str(meta_raw["term_name"]),
                "start_date": str(meta_raw["start_date"]),
                "end_date": str(meta_raw["end_date"]),
                "weeks": weeks,
                "imported_at": str(meta_raw.get("imported_at") or now),
            }
        if isinstance(meta_raw.get("source_count"), int) and meta_raw["source_count"] > 0:
            source_count = meta_raw["source_count"]
        if isinstance(meta_raw.get("periods"), list):
            for item in meta_raw["periods"]:
                periods.append(
                    {
                        "number": int(item["number"]),
                        "start": str(item["start"]),
                        "end": str(item["end"]),
                    }
                )

    rooms: dict[str, str] = {}
    for room in payload.get("rooms", []):
        if isinstance(room, dict) and room.get("number"):
            number = str(room["number"]).strip()
            name = str(room.get("name") or number).strip()
            rooms[number] = name

    schedules: list[tuple[str, str, str, str]] = []
    days = payload.get("days")
    if isinstance(days, dict):
        for date_str, room_map in days.items():
            if not isinstance(room_map, dict):
                continue
            for room_number, slots in room_map.items():
                if not isinstance(slots, list):
                    continue
                room_num = str(room_number).strip()
                rooms.setdefault(room_num, room_num)
                for slot in slots:
                    if not isinstance(slot, dict):
                        continue
                    start = str(slot.get("start") or slot.get("start_time") or "")
                    end = str(slot.get("end") or slot.get("end_time") or "")
                    schedules.append(_validate_slot(str(date_str), room_num, start, end))

    flat_schedules = payload.get("schedules")
    if isinstance(flat_schedules, list):
        for item in flat_schedules:
            if not isinstance(item, dict):
                continue
            room_num = str(item.get("room_number") or item.get("room") or "").strip()
            room_name = str(item.get("room_name") or "").strip()
            if room_num:
                if room_name:
                    rooms[room_num] = room_name
                else:
                    rooms.setdefault(room_num, room_num)
            start = str(item.get("start") or item.get("start_time") or "")
            end = str(item.get("end") or item.get("end_time") or "")
            schedules.append(_validate_slot(str(item.get("date") or ""), room_num, start, end))

    if not rooms and not schedules:
        raise ValueError("未在文件中找到任何教室或排课记录。")

    return ParsedSource(
        name=path.stem,
        file=path.name,
        imported_at=meta_clean["imported_at"] if meta_clean else now,
        source_count=source_count,
        meta=meta_clean,
        periods=periods,
        rooms=rooms,
        schedules=schedules,
    )


def parse_html_snapshot(path: Path) -> ParsedSource:
    """Extract window.EMPTY_ROOM_OFFLINE JSON from an offline HTML snapshot."""
    text = path.read_text(encoding="utf-8")
    marker = "window.EMPTY_ROOM_OFFLINE"
    idx = text.find(marker)
    if idx == -1:
        raise ValueError("HTML 文件中未找到 window.EMPTY_ROOM_OFFLINE 数据。")
    eq_idx = text.find("=", idx + len(marker))
    if eq_idx == -1:
        raise ValueError("HTML 文件中 window.EMPTY_ROOM_OFFLINE 格式不完整。")
    json_start = eq_idx + 1
    while json_start < len(text) and text[json_start].isspace():
        json_start += 1
    decoder = json.JSONDecoder()
    payload, _ = decoder.raw_decode(text, json_start)
    if not isinstance(payload, dict):
        raise ValueError("HTML 内嵌数据不是有效的 JSON 对象。")
    return _parse_structured_payload(payload, path)


def parse_json_file(path: Path) -> ParsedSource:
    """Parse a JSON schedule file (either snapshot format or flat schedules list)."""
    payload = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(payload, dict):
        raise ValueError("JSON 根节点必须是对象。")
    return _parse_structured_payload(payload, path)


def parse_csv_file(path: Path) -> ParsedSource:
    """Parse a CSV file with columns: date, room_number, start, end [, room_name]."""
    rooms: dict[str, str] = {}
    schedules: list[tuple[str, str, str, str]] = []
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames:
            raise ValueError("CSV 文件缺少表头。")
        headers = {name.strip().lower() for name in reader.fieldnames if name}
        has_start = "start" in headers or "start_time" in headers
        has_end = "end" in headers or "end_time" in headers
        if "date" not in headers or "room_number" not in headers or not (has_start and has_end):
            raise ValueError("CSV 必须包含 date, room_number, start(或 start_time), end(或 end_time) 列。")

        for line_no, raw_row in enumerate(reader, start=2):
            row = {k.strip().lower(): (v or "").strip() for k, v in raw_row.items() if k}
            if not any(row.values()):
                continue
            try:
                date_str = row.get("date", "")
                room_num = row.get("room_number", "")
                start = row.get("start") or row.get("start_time") or ""
                end = row.get("end") or row.get("end_time") or ""
                slot = _validate_slot(date_str, room_num, start, end)
            except ValueError as exc:
                raise ValueError(f"第 {line_no} 行格式错误: {exc}") from exc

            room_name = row.get("room_name", "")
            if room_name:
                rooms[slot[1]] = room_name
            else:
                rooms.setdefault(slot[1], slot[1])
            schedules.append(slot)

    if not schedules:
        raise ValueError("CSV 文件中没有有效的排课记录。")

    return ParsedSource(
        name=path.stem,
        file=path.name,
        imported_at=now_beijing_iso(),
        source_count=1,
        rooms=rooms,
        schedules=schedules,
    )


def parse_source_file(path: Path) -> ParsedSource:
    """Dispatch parsing based on file extension."""
    suffix = path.suffix.lower()
    if suffix in {".html", ".htm"}:
        return parse_html_snapshot(path)
    if suffix == ".json":
        return parse_json_file(path)
    if suffix == ".csv":
        return parse_csv_file(path)
    raise ValueError(f"不支持的文件格式: {suffix}")


def discover_source_files(
    sources_dir: Path | str = DEFAULT_SOURCES_DIR,
    fallback_html: Path | str = FALLBACK_HTML_PATH,
) -> list[Path]:
    """Return importable files from sources_dir, falling back to the bundled sample schedule."""
    src_dir = Path(sources_dir)
    if src_dir.is_dir():
        files = sorted(
            p for p in src_dir.iterdir() if p.is_file() and p.suffix.lower() in SUPPORTED_EXTENSIONS
        )
        if files:
            return files

    fallback = Path(fallback_html)
    if fallback.is_file():
        return [fallback]
    return []


def import_sources(
    db_path: Path | str,
    source_paths: list[Path | str] | None = None,
    sources_dir: Path | str = DEFAULT_SOURCES_DIR,
    fallback_html: Path | str = FALLBACK_HTML_PATH,
) -> dict[str, Any]:
    """Import schedule sources into SQLite atomically and return updated metadata."""
    init_db(db_path)

    if source_paths is not None:
        files = [Path(p) for p in source_paths]
    else:
        files = discover_source_files(sources_dir=sources_dir, fallback_html=fallback_html)

    if not files:
        raise ValueError("未找到可导入的课表文件，请在 sources/ 目录放入 .html/.json/.csv 文件。")

    parsed_list: list[ParsedSource] = []
    issues: list[tuple[str, str]] = []
    for file_path in files:
        try:
            parsed_list.append(parse_source_file(file_path))
        except Exception as exc:  # noqa: BLE001 - collect per-file parse issues
            issues.append((file_path.name, str(exc)))

    if not parsed_list:
        with get_connection(db_path) as conn:
            conn.execute("DELETE FROM import_issues")
            conn.executemany(
                "INSERT INTO import_issues (file, message) VALUES (?, ?)",
                issues,
            )
        raise ValueError(f"所有课表文件均导入失败: {issues[0][0]} · {issues[0][1]}")

    now = now_beijing_iso()
    merged_meta: dict[str, Any] | None = None
    meta_owner: str | None = None
    meta_conflict = False
    merged_periods: list[dict[str, Any]] = []
    periods_owner: str | None = None
    periods_conflict = False
    merged_rooms: dict[str, str] = {}
    total_source_count = 0

    for item in parsed_list:
        total_source_count += item.source_count
        if item.meta:
            if merged_meta is not None:
                prev_sig = (
                    merged_meta["term_name"],
                    merged_meta["start_date"],
                    merged_meta["end_date"],
                    int(merged_meta["weeks"]),
                )
                curr_sig = (
                    item.meta["term_name"],
                    item.meta["start_date"],
                    item.meta["end_date"],
                    int(item.meta["weeks"]),
                )
                if curr_sig != prev_sig:
                    meta_conflict = True
            merged_meta = item.meta
            meta_owner = item.file
        if item.periods:
            if merged_periods and item.periods != merged_periods:
                periods_conflict = True
            merged_periods = item.periods
            periods_owner = item.file
        for room_num, room_name in item.rooms.items():
            # Prefer a descriptive room name over a bare room number
            existing = merged_rooms.get(room_num)
            if not existing or (existing == room_num and room_name != room_num):
                merged_rooms[room_num] = room_name

    if meta_conflict and meta_owner:
        issues.append(
            (meta_owner, f"检测到多个文件包含不同的学期元数据，已采用 {meta_owner} 的配置。")
        )
    if periods_conflict and periods_owner:
        issues.append(
            (periods_owner, f"检测到多个文件包含不同的节次配置，已采用 {periods_owner} 的配置。")
        )

    all_dates = [slot[0] for item in parsed_list for slot in item.schedules]

    with get_connection(db_path) as conn:
        if merged_meta is None:
            min_date = min(all_dates) if all_dates else dt.date.today().isoformat()
            max_date = max(all_dates) if all_dates else min_date
            span_days = (dt.date.fromisoformat(max_date) - dt.date.fromisoformat(min_date)).days
            merged_meta = {
                "term_name": "自定义学期课表",
                "start_date": min_date,
                "end_date": max_date,
                "weeks": max(1, span_days // 7 + 1),
            }

        if not merged_periods:
            existing_periods = conn.execute(
                "SELECT number, start_time, end_time FROM periods ORDER BY number"
            ).fetchall()
            if existing_periods:
                merged_periods = [
                    {"number": r["number"], "start": r["start_time"], "end": r["end_time"]}
                    for r in existing_periods
                ]
            else:
                merged_periods = DEFAULT_PERIODS

        conn.execute("DELETE FROM schedules")
        conn.execute("DELETE FROM sources")
        conn.execute("DELETE FROM import_issues")
        conn.execute("DELETE FROM rooms")
        conn.execute("DELETE FROM periods")
        conn.execute("DELETE FROM term_meta")

        conn.execute(
            """
            INSERT INTO term_meta (id, term_name, start_date, end_date, weeks, source_count, imported_at)
            VALUES (1, ?, ?, ?, ?, ?, ?)
            """,
            (
                merged_meta["term_name"],
                merged_meta["start_date"],
                merged_meta["end_date"],
                int(merged_meta["weeks"]),
                total_source_count,
                now,
            ),
        )

        conn.executemany(
            "INSERT INTO periods (number, start_time, end_time) VALUES (?, ?, ?)",
            [(p["number"], p["start"], p["end"]) for p in merged_periods],
        )

        conn.executemany(
            "INSERT INTO rooms (number, name) VALUES (?, ?)",
            list(merged_rooms.items()),
        )

        for item in parsed_list:
            cur = conn.execute(
                "INSERT INTO sources (name, file, imported_at) VALUES (?, ?, ?)",
                (item.name, item.file, now),
            )
            source_id = cur.lastrowid
            conn.executemany(
                """
                INSERT OR IGNORE INTO schedules (date, room_number, start_time, end_time, source_id)
                VALUES (?, ?, ?, ?, ?)
                """,
                [(d, r, s, e, source_id) for d, r, s, e in item.schedules],
            )

        if issues:
            conn.executemany(
                "INSERT INTO import_issues (file, message) VALUES (?, ?)",
                issues,
            )

    return get_meta(db_path)
