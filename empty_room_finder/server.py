"""Local Python standard-library HTTP server for EmptyRoomFinder."""

from __future__ import annotations

import ipaddress
import json
import socket
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from . import DEFAULT_DB_PATH, DEFAULT_SOURCES_DIR, FALLBACK_HTML_PATH, WEB_DIR
from .db import get_meta, is_initialized, query_availability
from .exporter import build_offline_html
from .importer import import_sources

STATIC_FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "application/javascript; charset=utf-8"),
}


_EXCLUDED_V4_NETS = (
    ipaddress.IPv4Network("127.0.0.0/8"),
    ipaddress.IPv4Network("169.254.0.0/16"),
    ipaddress.IPv4Network("100.64.0.0/10"),
    ipaddress.IPv4Network("198.18.0.0/15"),
)
_RFC1918_PRIORITY_NETS = (
    (0, ipaddress.IPv4Network("192.168.0.0/16")),
    (1, ipaddress.IPv4Network("10.0.0.0/8")),
    (2, ipaddress.IPv4Network("172.16.0.0/12")),
)
_LOOPBACK_CLIENTS = {"127.0.0.1", "::1", "::ffff:127.0.0.1"}


def _lan_ip_priority(ip_str: str) -> int | None:
    try:
        addr = ipaddress.IPv4Address(ip_str)
    except ipaddress.AddressValueError:
        return None
    if any(addr in net for net in _EXCLUDED_V4_NETS):
        return None
    for priority, net in _RFC1918_PRIORITY_NETS:
        if addr in net:
            return priority
    return None


def discover_lan_urls(host: str, port: int) -> list[str]:
    """Return likely RFC1918 LAN URLs that phones on the same network can open."""
    if host not in {"0.0.0.0", "::", ""}:
        return []

    candidates: list[tuple[int, int, str]] = []
    seen: set[str] = set()

    def _add_candidate(ip: str) -> None:
        if not ip or ip in seen:
            return
        priority = _lan_ip_priority(ip)
        if priority is None:
            return
        seen.add(ip)
        candidates.append((priority, len(candidates), ip))

    # Probe primary outbound interface without transmitting packets
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("10.255.255.255", 1))
            _add_candidate(sock.getsockname()[0])
    except OSError:
        pass

    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            _add_candidate(info[4][0])
    except OSError:
        pass

    candidates.sort(key=lambda item: (item[0], item[1]))
    return [f"http://{ip}:{port}/" for _, _, ip in candidates]


class EmptyRoomHTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer carrying application paths and reload lock."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        *,
        db_path: Path,
        sources_dir: Path,
        fallback_html: Path,
        web_dir: Path,
        bind_host: str,
        allow_lan_reload: bool = False,
    ) -> None:
        self.db_path = db_path
        self.sources_dir = sources_dir
        self.fallback_html = fallback_html
        self.web_dir = web_dir
        self.bind_host = bind_host
        self.allow_lan_reload = allow_lan_reload
        self.reload_lock = threading.Lock()
        super().__init__(server_address, EmptyRoomRequestHandler)

    def mobile_urls(self) -> list[str]:
        return discover_lan_urls(self.bind_host, self.server_port)


class EmptyRoomRequestHandler(BaseHTTPRequestHandler):
    """HTTP request handler serving static UI, JSON APIs, and offline HTML export."""

    server: EmptyRoomHTTPServer

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        super().log_message(format, *args)

    def _send_bytes(
        self,
        body: bytes,
        *,
        status: int = HTTPStatus.OK,
        content_type: str,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if extra_headers:
            for key, value in extra_headers.items():
                self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, data: Any, status: int = HTTPStatus.OK) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self._send_bytes(body, status=status, content_type="application/json; charset=utf-8")

    def _send_error_json(self, message: str, status: int = HTTPStatus.BAD_REQUEST) -> None:
        self._send_json({"error": message}, status=status)

    def _is_loopback_client(self) -> bool:
        client_ip = self.client_address[0] if self.client_address else ""
        return client_ip in _LOOPBACK_CLIENTS

    def _can_reload(self) -> bool:
        return self.server.allow_lan_reload or self._is_loopback_client()

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path

        if path in STATIC_FILES:
            filename, content_type = STATIC_FILES[path]
            file_path = self.server.web_dir / filename
            if not file_path.is_file():
                self._send_error_json(f"静态资源不存在: {filename}", status=HTTPStatus.NOT_FOUND)
                return
            self._send_bytes(file_path.read_bytes(), content_type=content_type)
            return

        if path == "/api/meta":
            try:
                data = get_meta(self.server.db_path, mobile_urls=self.server.mobile_urls())
            except ValueError as exc:
                self._send_error_json(str(exc), status=HTTPStatus.INTERNAL_SERVER_ERROR)
                return
            data["can_reload"] = self._can_reload()
            self._send_json(data)
            return

        if path == "/api/availability":
            params = parse_qs(parsed.query, keep_blank_values=True)
            date_str = params.get("date", [""])[0].strip()
            start_time = params.get("start", [""])[0].strip()
            end_time = params.get("end", [""])[0].strip()
            try:
                result = query_availability(self.server.db_path, date_str, start_time, end_time)
            except ValueError as exc:
                self._send_error_json(str(exc), status=HTTPStatus.BAD_REQUEST)
                return
            self._send_json(result)
            return

        if path == "/mobile.html":
            try:
                html = build_offline_html(self.server.db_path, web_dir=self.server.web_dir)
            except Exception as exc:  # noqa: BLE001
                self._send_error_json(f"导出离线页失败: {exc}", status=HTTPStatus.INTERNAL_SERVER_ERROR)
                return
            self._send_bytes(
                html.encode("utf-8"),
                content_type="text/html; charset=utf-8",
                extra_headers={
                    "Content-Disposition": 'attachment; filename="EmptyRoomFinder-offline.html"'
                },
            )
            return

        self._send_error_json("请求的接口不存在。", status=HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        if parsed.path == "/api/reload":
            if not self._can_reload():
                self._send_error_json(
                    "仅允许本机回环地址重载课表；如需局域网重载请使用 --allow-lan-reload 启动。",
                    status=HTTPStatus.FORBIDDEN,
                )
                return
            with self.server.reload_lock:
                try:
                    meta = import_sources(
                        self.server.db_path,
                        sources_dir=self.server.sources_dir,
                        fallback_html=self.server.fallback_html,
                    )
                    meta["can_reload"] = self._can_reload()
                    meta["mobile_urls"] = self.server.mobile_urls()
                except ValueError as exc:
                    self._send_error_json(str(exc), status=HTTPStatus.BAD_REQUEST)
                    return
                except Exception as exc:  # noqa: BLE001
                    self._send_error_json(
                        f"重新读取课表失败: {exc}", status=HTTPStatus.INTERNAL_SERVER_ERROR
                    )
                    return
            self._send_json(meta)
            return

        self._send_error_json("不支持的请求路径。", status=HTTPStatus.NOT_FOUND)


def create_server(
    host: str = "0.0.0.0",
    port: int = 8000,
    *,
    db_path: Path | str = DEFAULT_DB_PATH,
    sources_dir: Path | str = DEFAULT_SOURCES_DIR,
    fallback_html: Path | str = FALLBACK_HTML_PATH,
    web_dir: Path | str = WEB_DIR,
    auto_init: bool = True,
    allow_lan_reload: bool = False,
) -> EmptyRoomHTTPServer:
    """Create and return a configured EmptyRoomHTTPServer instance."""
    db_file = Path(db_path)
    src_dir = Path(sources_dir)
    fallback_file = Path(fallback_html)
    web_root = Path(web_dir)

    if auto_init and not is_initialized(db_file):
        import_sources(db_file, sources_dir=src_dir, fallback_html=fallback_file)

    return EmptyRoomHTTPServer(
        (host, port),
        db_path=db_file,
        sources_dir=src_dir,
        fallback_html=fallback_file,
        web_dir=web_root,
        bind_host=host,
        allow_lan_reload=allow_lan_reload,
    )
