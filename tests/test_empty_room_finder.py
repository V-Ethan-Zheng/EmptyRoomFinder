"""Automated tests for EmptyRoomFinder SQLite backend, importer, exporter, server, and CLI."""

from __future__ import annotations

import json
import socket
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

import app as cli_app
from empty_room_finder import DEFAULT_SAMPLE_PATH, FALLBACK_HTML_PATH, WEB_DIR
from empty_room_finder.db import (
    get_connection,
    get_meta,
    get_snapshot_payload,
    query_availability,
    resolve_week_query,
)
from empty_room_finder.exporter import build_offline_html
from empty_room_finder.importer import import_sources, parse_html_snapshot, parse_source_file
from empty_room_finder.server import create_server, discover_lan_urls


class EmptyRoomFinderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self.tmp.name)
        self.db_path = self.tmp_dir / "test_empty_rooms.db"
        self.sources_dir = self.tmp_dir / "sources"
        self.sources_dir.mkdir()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_import_fallback_sample_integrity_and_idempotency(self) -> None:
        self.assertEqual(FALLBACK_HTML_PATH, DEFAULT_SAMPLE_PATH)
        meta = import_sources(
            self.db_path,
            sources_dir=self.sources_dir,
            fallback_html=FALLBACK_HTML_PATH,
        )
        self.assertEqual(meta["term_name"], "2026-2027学年示例学期")
        self.assertEqual(meta["room_count"], 8)
        self.assertEqual(meta["source_count"], 3)
        self.assertEqual(meta["weeks"], 2)
        self.assertEqual(len(meta["periods"]), 12)
        self.assertEqual(meta["issues"], [])

        with get_connection(self.db_path) as conn:
            slot_count = conn.execute("SELECT COUNT(*) FROM schedules").fetchone()[0]
        self.assertEqual(slot_count, 56)

        # Re-importing must stay idempotent
        import_sources(
            self.db_path,
            sources_dir=self.sources_dir,
            fallback_html=FALLBACK_HTML_PATH,
        )
        with get_connection(self.db_path) as conn:
            slot_count_after = conn.execute("SELECT COUNT(*) FROM schedules").fetchone()[0]
        self.assertEqual(slot_count_after, 56)

    def test_query_availability_matches_snapshot_and_boundary_rules(self) -> None:
        import_sources(
            self.db_path,
            sources_dir=self.sources_dir,
            fallback_html=FALLBACK_HTML_PATH,
        )
        parsed = parse_source_file(FALLBACK_HTML_PATH)
        self.assertEqual(len(parsed.rooms), 8)

        # Verify parse_html_snapshot on exported offline HTML as well
        exported_html = self.tmp_dir / "snapshot.html"
        exported_html.write_text(build_offline_html(self.db_path, web_dir=WEB_DIR), encoding="utf-8")
        reparsed_html = parse_html_snapshot(exported_html)
        self.assertEqual(len(reparsed_html.rooms), 8)
        self.assertEqual(len(reparsed_html.schedules), 56)

        # On 2026-09-07: A101 has 14:00-15:35, A102 has 10:05-11:40 and 16:05-17:40
        res = query_availability(self.db_path, "2026-09-07", "14:00", "15:35")
        self.assertEqual(res["week"], 1)
        self.assertEqual(res["weekday"], 1)
        by_num = {r["number"]: r for r in res["rooms"]}

        self.assertFalse(by_num["A101"]["available"])
        self.assertTrue(by_num["A102"]["available"])
        self.assertEqual(by_num["A102"]["next_class"], "16:05")

        # Boundary test: end == lesson.start (15:35-16:05) should NOT conflict with 16:05-17:40
        boundary = query_availability(self.db_path, "2026-09-07", "15:35", "16:05")
        by_num_b = {r["number"]: r for r in boundary["rooms"]}
        self.assertTrue(by_num_b["A102"]["available"])
        self.assertEqual(by_num_b["A102"]["next_class"], "16:05")
        self.assertTrue(by_num_b["A101"]["available"])
        self.assertIsNone(by_num_b["A101"]["next_class"])

        # Out-of-term date and inverted time range must raise ValueError
        with self.assertRaises(ValueError):
            query_availability(self.db_path, "2025-01-01", "14:00", "15:35")
        with self.assertRaises(ValueError):
            query_availability(self.db_path, "2026-09-07", "16:00", "14:00")

        # Week/period resolution
        date_str, start_t, end_t = resolve_week_query(self.db_path, 1, 1, 5, 6)
        self.assertEqual((date_str, start_t, end_t), ("2026-09-07", "14:00", "15:35"))

    def test_multi_format_csv_json_and_issue_reporting(self) -> None:
        csv_file = self.sources_dir / "01_extra.csv"
        csv_file.write_text(
            "date,room_number,start,end,room_name\n"
            "2026-09-07,A299,08:00,09:35,教学楼A 299 教室\n"
            "2026-09-07,A299,08:00,09:35,教学楼A 299 教室\n",  # duplicate row
            encoding="utf-8-sig",
        )
        json_file = self.sources_dir / "02_extra.json"
        json_file.write_text(
            json.dumps(
                {
                    "meta": {
                        "term_name": "测试学期",
                        "start_date": "2026-09-07",
                        "end_date": "2026-10-04",
                        "weeks": 4,
                    },
                    "schedules": [
                        {
                            "date": "2026-09-07",
                            "room_number": "A298",
                            "room_name": "教学楼A 298 教室",
                            "start": "10:05",
                            "end": "11:40",
                        }
                    ],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        broken_file = self.sources_dir / "03_broken.json"
        broken_file.write_text("{not valid json", encoding="utf-8")

        meta = import_sources(
            self.db_path,
            sources_dir=self.sources_dir,
            fallback_html=FALLBACK_HTML_PATH,
        )
        self.assertEqual(meta["term_name"], "测试学期")
        self.assertEqual(meta["room_count"], 2)
        self.assertEqual(len(meta["issues"]), 1)
        self.assertEqual(meta["issues"][0]["file"], "03_broken.json")

        res = query_availability(self.db_path, "2026-09-07", "08:00", "09:35")
        by_num = {r["number"]: r for r in res["rooms"]}
        self.assertFalse(by_num["A299"]["available"])
        self.assertEqual(len(by_num["A299"]["classes"]), 1)  # deduplicated
        self.assertTrue(by_num["A298"]["available"])
        self.assertEqual(by_num["A298"]["next_class"], "10:05")

    def test_pure_csv_import_recalculates_term_dates_without_inheriting_stale_meta(self) -> None:
        # First initialize DB with default 2026-09-07..2026-09-20 schedule
        initial = import_sources(
            self.db_path,
            sources_dir=self.sources_dir,
            fallback_html=FALLBACK_HTML_PATH,
        )
        self.assertEqual(initial["start_date"], "2026-09-07")

        # Now place a pure CSV for a completely different term (spring 2027) in sources/
        spring_csv = self.sources_dir / "spring.csv"
        spring_csv.write_text(
            "date,room_number,start,end,room_name\n"
            "2027-03-01,B101,08:00,09:35,教学楼B 101\n"
            "2027-03-10,B101,14:00,15:35,教学楼B 101\n",
            encoding="utf-8",
        )
        updated = import_sources(
            self.db_path,
            sources_dir=self.sources_dir,
            fallback_html=FALLBACK_HTML_PATH,
        )
        self.assertEqual(updated["start_date"], "2027-03-01")
        self.assertEqual(updated["end_date"], "2027-03-10")
        self.assertEqual(updated["weeks"], 2)
        self.assertEqual(updated["room_count"], 1)

        res = query_availability(self.db_path, "2027-03-01", "08:00", "09:35")
        self.assertFalse(res["rooms"][0]["available"])

    def test_invalid_term_metadata_and_multi_source_conflict_warnings(self) -> None:
        bad_dates = self.tmp_dir / "bad_dates.json"
        bad_dates.write_text(
            json.dumps(
                {
                    "meta": {
                        "term_name": "非法学期",
                        "start_date": "2026-09-10",
                        "end_date": "2026-09-01",
                        "weeks": 1,
                    },
                    "schedules": [
                        {"date": "2026-09-05", "room_number": "A101", "start": "08:00", "end": "09:35"}
                    ],
                }
            ),
            encoding="utf-8",
        )
        with self.assertRaises(ValueError):
            parse_source_file(bad_dates)

        bad_weeks = self.tmp_dir / "bad_weeks.json"
        bad_weeks.write_text(
            json.dumps(
                {
                    "meta": {
                        "term_name": "零周学期",
                        "start_date": "2026-09-01",
                        "end_date": "2026-09-10",
                        "weeks": 0,
                    },
                    "schedules": [
                        {"date": "2026-09-05", "room_number": "A101", "start": "08:00", "end": "09:35"}
                    ],
                }
            ),
            encoding="utf-8",
        )
        with self.assertRaises(ValueError):
            parse_source_file(bad_weeks)

        # Two files with conflicting meta & periods should emit import_issues warnings
        first = self.sources_dir / "01_first.json"
        first.write_text(
            json.dumps(
                {
                    "meta": {
                        "term_name": "学期一",
                        "start_date": "2026-09-07",
                        "end_date": "2026-09-13",
                        "weeks": 1,
                        "periods": [{"number": 1, "start": "08:00", "end": "08:45"}],
                    },
                    "schedules": [
                        {"date": "2026-09-07", "room_number": "A101", "start": "08:00", "end": "08:45"}
                    ],
                }
            ),
            encoding="utf-8",
        )
        second = self.sources_dir / "02_second.json"
        second.write_text(
            json.dumps(
                {
                    "meta": {
                        "term_name": "学期二",
                        "start_date": "2026-09-07",
                        "end_date": "2026-09-20",
                        "weeks": 2,
                        "periods": [{"number": 1, "start": "08:30", "end": "09:15"}],
                    },
                    "schedules": [
                        {"date": "2026-09-08", "room_number": "A102", "start": "08:30", "end": "09:15"}
                    ],
                }
            ),
            encoding="utf-8",
        )
        meta = import_sources(self.db_path, sources_dir=self.sources_dir, fallback_html=FALLBACK_HTML_PATH)
        self.assertEqual(meta["term_name"], "学期二")
        self.assertEqual(len(meta["issues"]), 2)
        self.assertTrue(any("学期元数据" in issue["message"] for issue in meta["issues"]))
        self.assertTrue(any("节次配置" in issue["message"] for issue in meta["issues"]))

    def test_exporter_escapes_html_significant_characters_and_snapshot_payload(self) -> None:
        xss_json = self.sources_dir / "xss.json"
        xss_json.write_text(
            json.dumps(
                {
                    "meta": {
                        "term_name": "安全测试&演示",
                        "start_date": "2026-09-07",
                        "end_date": "2026-09-13",
                        "weeks": 1,
                    },
                    "rooms": [
                        {"number": "A101", "name": "<!--<script>alert(1)</script>&测试"}
                    ],
                    "schedules": [
                        {"date": "2026-09-07", "room_number": "A101", "start": "08:00", "end": "09:35"}
                    ],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        import_sources(self.db_path, sources_dir=self.sources_dir, fallback_html=FALLBACK_HTML_PATH)
        payload = get_snapshot_payload(self.db_path)
        self.assertEqual(payload["rooms"][0]["name"], "<!--<script>alert(1)</script>&测试")

        html = build_offline_html(self.db_path, web_dir=WEB_DIR)
        marker = "window.EMPTY_ROOM_OFFLINE="
        idx = html.index(marker) + len(marker)
        line_end = html.index(";\n", idx)
        embedded_json = html[idx:line_end]
        self.assertNotIn("<!--", embedded_json)
        self.assertNotIn("<script", embedded_json)
        self.assertNotIn("</script", embedded_json)
        self.assertNotIn("&", embedded_json)
        self.assertIn("\\u003c!--\\u003cscript\\u003e", embedded_json)
        self.assertIn("\\u0026", embedded_json)

    def test_http_server_endpoints_and_offline_export(self) -> None:
        server = create_server(
            host="127.0.0.1",
            port=0,
            db_path=self.db_path,
            sources_dir=self.sources_dir,
            fallback_html=FALLBACK_HTML_PATH,
            web_dir=WEB_DIR,
            auto_init=True,
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{server.server_port}"

        try:
            # GET /
            with urllib.request.urlopen(f"{base}/") as resp:
                self.assertEqual(resp.status, 200)
                body = resp.read().decode("utf-8")
                self.assertIn("EmptyRoomFinder", body)
                self.assertIn('/app.js', body)
                self.assertIn("通用教学楼空教室查询", body)
                self.assertNotIn("\u79d1\u6280\u697c", body)
                self.assertNotIn("\u65b0\u6821\u533a", body)

            # GET /api/meta
            with urllib.request.urlopen(f"{base}/api/meta") as resp:
                self.assertEqual(resp.status, 200)
                meta = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(meta["can_reload"])
                self.assertEqual(meta["room_count"], 8)

            # GET /api/availability
            with urllib.request.urlopen(
                f"{base}/api/availability?date=2026-09-07&start=14:00&end=15:35"
            ) as resp:
                self.assertEqual(resp.status, 200)
                avail = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(avail["week"], 1)
                self.assertEqual(len(avail["rooms"]), 8)

            # Invalid query -> 400 JSON
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(
                    f"{base}/api/availability?date=2026-09-07&start=16:00&end=14:00"
                )
            self.assertEqual(ctx.exception.code, 400)

            # POST /api/reload (loopback allowed)
            req = urllib.request.Request(f"{base}/api/reload", method="POST")
            with urllib.request.urlopen(req) as resp:
                self.assertEqual(resp.status, 200)
                reloaded = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(reloaded["room_count"], 8)

            # GET /mobile.html
            with urllib.request.urlopen(f"{base}/mobile.html") as resp:
                self.assertEqual(resp.status, 200)
                offline_html = resp.read().decode("utf-8")
                self.assertIn("window.EMPTY_ROOM_OFFLINE=", offline_html)
                self.assertIn("2026-2027学年示例学期", offline_html)
                self.assertNotIn('<script src="/app.js"></script>', offline_html)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_reload_rejects_non_loopback_unless_allow_lan_reload(self) -> None:
        server = create_server(
            host="127.0.0.1",
            port=0,
            db_path=self.db_path,
            sources_dir=self.sources_dir,
            fallback_html=FALLBACK_HTML_PATH,
            web_dir=WEB_DIR,
            auto_init=True,
            allow_lan_reload=False,
        )
        # Simulate a non-loopback LAN client via a fake socket/handler invocation
        responses: list[tuple[int, dict]] = []

        class FakeHandler(server.RequestHandlerClass):
            def __init__(self, path: str, method: str, client_ip: str) -> None:
                self.server = server
                self.path = path
                self.command = method
                self.client_address = (client_ip, 54321)

            def _send_json(self, data: object, status: int = 200) -> None:
                responses.append((int(status), data))  # type: ignore[arg-type]

        try:
            FakeHandler("/api/meta", "GET", "192.168.1.55").do_GET()
            self.assertEqual(responses[-1][0], 200)
            self.assertFalse(responses[-1][1]["can_reload"])

            FakeHandler("/api/reload", "POST", "192.168.1.55").do_POST()
            self.assertEqual(responses[-1][0], 403)
            self.assertIn("error", responses[-1][1])

            server.allow_lan_reload = True
            FakeHandler("/api/meta", "GET", "192.168.1.55").do_GET()
            self.assertEqual(responses[-1][0], 200)
            self.assertTrue(responses[-1][1]["can_reload"])

            FakeHandler("/api/reload", "POST", "192.168.1.55").do_POST()
            self.assertEqual(responses[-1][0], 200)
        finally:
            server.server_close()

    def test_discover_lan_urls_filters_virtual_ips_and_prioritizes_rfc1918(self) -> None:
        fake_addrinfo = [
            (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("198.18.0.1", 0)),
            (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("169.254.12.3", 0)),
            (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("100.64.1.2", 0)),
            (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("172.16.5.8", 0)),
            (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("10.0.0.12", 0)),
            (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("192.168.0.110", 0)),
            (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("127.0.0.1", 0)),
        ]

        class FakeSocket:
            def __enter__(self) -> FakeSocket:
                return self

            def __exit__(self, *args: object) -> None:
                return None

            def connect(self, addr: tuple[str, int]) -> None:
                return None

            def getsockname(self) -> tuple[str, int]:
                return ("198.18.0.1", 0)

        with (
            patch("empty_room_finder.server.socket.socket", return_value=FakeSocket()),
            patch("empty_room_finder.server.socket.getaddrinfo", return_value=fake_addrinfo),
        ):
            urls = discover_lan_urls("0.0.0.0", 8000)

        self.assertEqual(
            urls,
            [
                "http://192.168.0.110:8000/",
                "http://10.0.0.12:8000/",
                "http://172.16.5.8:8000/",
            ],
        )

    def test_cli_init_query_and_export(self) -> None:
        out_html = self.tmp_dir / "exported.html"
        rc_init = cli_app.main(
            ["--db", str(self.db_path), "--sources-dir", str(self.sources_dir), "init"]
        )
        self.assertEqual(rc_init, 0)

        rc_query = cli_app.main(
            [
                "--db",
                str(self.db_path),
                "--sources-dir",
                str(self.sources_dir),
                "query",
                "--week",
                "1",
                "--weekday",
                "1",
                "--first-period",
                "5",
                "--last-period",
                "6",
                "--json",
            ]
        )
        self.assertEqual(rc_query, 0)

        rc_export = cli_app.main(
            [
                "--db",
                str(self.db_path),
                "--sources-dir",
                str(self.sources_dir),
                "export",
                "--output",
                str(out_html),
            ]
        )
        self.assertEqual(rc_export, 0)
        self.assertTrue(out_html.is_file())
        # Verify exported HTML can itself be re-parsed as a valid snapshot
        reparsed = parse_html_snapshot(out_html)
        self.assertEqual(len(reparsed.rooms), 8)
        self.assertEqual(len(reparsed.schedules), 56)


if __name__ == "__main__":
    unittest.main()
