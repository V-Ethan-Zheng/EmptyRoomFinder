"""CLI entry point for EmptyRoomFinder (SQLite + Python local implementation)."""

from __future__ import annotations

import argparse
import json
import sys
import webbrowser
from pathlib import Path

from empty_room_finder import (
    DEFAULT_DB_PATH,
    DEFAULT_SOURCES_DIR,
    FALLBACK_HTML_PATH,
    PROJECT_ROOT,
    WEB_DIR,
)
from empty_room_finder.db import is_initialized, query_availability, resolve_week_query
from empty_room_finder.exporter import export_offline_html
from empty_room_finder.importer import import_sources
from empty_room_finder.server import create_server

WEEKDAYS_ZH = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]


def _ensure_initialized(db_path: Path, sources_dir: Path) -> None:
    if not is_initialized(db_path):
        print(f"未检测到已初始化的数据库，正在自动导入课表到 {db_path} ...")
        meta = import_sources(db_path, sources_dir=sources_dir, fallback_html=FALLBACK_HTML_PATH)
        print(
            f"导入完成：{meta['term_name']} · {meta['room_count']} 间教室 · {meta['source_count']} 份课表"
        )


def cmd_init(args: argparse.Namespace) -> int:
    source_paths = [Path(p) for p in args.source] if args.source else None
    meta = import_sources(
        args.db,
        source_paths=source_paths,
        sources_dir=args.sources_dir,
        fallback_html=FALLBACK_HTML_PATH,
    )
    print(f"数据库已更新：{args.db}")
    print(
        f"学期：{meta['term_name']}（{meta['start_date']} 至 {meta['end_date']}，共 {meta['weeks']} 周）"
    )
    print(f"教室：{meta['room_count']} 间 | 课表来源：{meta['source_count']} 份")
    if meta["issues"]:
        print("导入提示：")
        for issue in meta["issues"]:
            print(f"  - {issue['file']}: {issue['message']}")
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    _ensure_initialized(args.db, args.sources_dir)
    server = create_server(
        host=args.host,
        port=args.port,
        db_path=args.db,
        sources_dir=args.sources_dir,
        fallback_html=FALLBACK_HTML_PATH,
        web_dir=WEB_DIR,
        auto_init=False,
        allow_lan_reload=args.allow_lan_reload,
    )
    local_url = f"http://127.0.0.1:{server.server_port}/"
    print(f"EmptyRoomFinder 本地服务已启动：{local_url}")
    print(f"SQLite 数据库：{args.db}")
    lan_urls = server.mobile_urls()
    if lan_urls:
        print("同一局域网手机访问地址：")
        for url in lan_urls:
            print(f"  - {url}")
    print("按 Ctrl+C 停止服务。")

    if args.open:
        webbrowser.open(local_url)

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n服务已停止。")
    finally:
        server.server_close()
    return 0


def cmd_query(args: argparse.Namespace) -> int:
    _ensure_initialized(args.db, args.sources_dir)

    if args.week is not None:
        if args.weekday is None or args.first_period is None:
            raise ValueError("按教学周查询时必须同时指定 --week、--weekday 和 --first-period。")
        last_period = args.last_period if args.last_period is not None else args.first_period
        date_str, start_time, end_time = resolve_week_query(
            args.db, args.week, args.weekday, args.first_period, last_period
        )
    else:
        if not args.date or not args.start or not args.end:
            raise ValueError("请指定 --date、--start 和 --end，或使用 --week / --weekday / --first-period。")
        date_str, start_time, end_time = args.date, args.start, args.end

    result = query_availability(args.db, date_str, start_time, end_time)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0

    available = [r for r in result["rooms"] if r["available"]]
    occupied = [r for r in result["rooms"] if not r["available"]]
    available.sort(key=lambda r: (r["next_class"] or "24:00"), reverse=True)

    weekday_label = WEEKDAYS_ZH[result["weekday"] - 1]
    print(
        f"{result['date']}（第 {result['week']} 周 · {weekday_label}）{result['start']}–{result['end']}"
    )
    print(f"全程空闲：{len(available)} / {len(result['rooms'])} 间")
    print("-" * 56)
    for room in available:
        next_hint = f"下次 {room['next_class']} 有课" if room["next_class"] else "今日无后续排课"
        print(f"[空闲] {room['number']:<10} {room['name']:<24} ({next_hint})")

    if args.show_occupied and occupied:
        print("-" * 56)
        for room in occupied:
            slots = ", ".join(f"{c['start']}-{c['end']}" for c in room["classes"])
            print(f"[有课] {room['number']:<10} {room['name']:<24} 当天排课: {slots}")
    return 0


def cmd_export(args: argparse.Namespace) -> int:
    _ensure_initialized(args.db, args.sources_dir)
    out_path = export_offline_html(args.db, args.output, web_dir=WEB_DIR)
    print(f"离线快照已导出：{out_path}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="app.py",
        description="EmptyRoomFinder · SQLite 数据库 + Python 本地空教室查询工具",
    )
    parser.add_argument(
        "--db",
        type=Path,
        default=DEFAULT_DB_PATH,
        help=f"SQLite 数据库文件路径（默认: {DEFAULT_DB_PATH}）",
    )
    parser.add_argument(
        "--sources-dir",
        type=Path,
        default=DEFAULT_SOURCES_DIR,
        help=f"课表数据源目录（默认: {DEFAULT_SOURCES_DIR}）",
    )

    subparsers = parser.add_subparsers(dest="command", required=True)

    serve_p = subparsers.add_parser("serve", help="启动本地 Web 服务")
    serve_p.add_argument("--host", default="0.0.0.0", help="绑定主机地址（默认: 0.0.0.0）")
    serve_p.add_argument("--port", type=int, default=8000, help="监听端口（默认: 8000）")
    serve_p.add_argument("--open", action="store_true", help="启动后自动打开默认浏览器")
    serve_p.add_argument(
        "--allow-lan-reload",
        action="store_true",
        help="允许局域网设备触发 POST /api/reload 重载课表（默认仅允许本机回环地址）",
    )
    serve_p.set_defaults(func=cmd_serve)

    init_p = subparsers.add_parser("init", help="初始化或重新导入 SQLite 课表数据库")
    init_p.add_argument(
        "--source",
        action="append",
        help="指定要导入的文件路径（可多次传入；省略则扫描 sources/ 或默认示例课表）",
    )
    init_p.set_defaults(func=cmd_init)

    query_p = subparsers.add_parser("query", help="在命令行直接查询空教室")
    query_p.add_argument("--date", help="查询日期 (YYYY-MM-DD)")
    query_p.add_argument("--start", help="开始时间 (HH:MM)")
    query_p.add_argument("--end", help="离开时间 (HH:MM)")
    query_p.add_argument("--week", type=int, help="教学周（如 1）")
    query_p.add_argument("--weekday", type=int, help="星期（1=周一 ... 7=周日）")
    query_p.add_argument("--first-period", type=int, help="起始节次（如 5）")
    query_p.add_argument("--last-period", type=int, help="结束节次（如 6，默认同起始节次）")
    query_p.add_argument("--show-occupied", action="store_true", help="同时显示有课的教室")
    query_p.add_argument("--json", action="store_true", help="以 JSON 格式输出结果")
    query_p.set_defaults(func=cmd_query)

    export_p = subparsers.add_parser("export", help="从 SQLite 导出单文件离线 HTML 快照")
    export_p.add_argument(
        "--output",
        type=Path,
        default=PROJECT_ROOT / "data" / "EmptyRoomFinder-offline.html",
        help="导出路径（默认: data/EmptyRoomFinder-offline.html）",
    )
    export_p.set_defaults(func=cmd_export)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except ValueError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
