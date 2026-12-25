"""Dynamic generator for self-contained offline HTML snapshots from SQLite."""

from __future__ import annotations

import json
from pathlib import Path

from . import WEB_DIR
from .db import get_snapshot_payload


def build_offline_html(db_path: Path | str, web_dir: Path | str = WEB_DIR) -> str:
    """Inline CSS, JS, and SQLite snapshot JSON into a standalone HTML document."""
    web_root = Path(web_dir)
    html = (web_root / "index.html").read_text(encoding="utf-8")
    css = (web_root / "style.css").read_text(encoding="utf-8")
    js = (web_root / "app.js").read_text(encoding="utf-8")

    payload = get_snapshot_payload(db_path)
    # Escape HTML-significant characters defensively inside embedded JSON
    payload_json = (
        json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
    )

    css_tag = '<link rel="stylesheet" href="/style.css">'
    js_tag = '<script src="/app.js"></script>'
    if css_tag not in html or js_tag not in html:
        raise ValueError("前端模板 web/index.html 缺少预期的样式或脚本占位标签。")

    html = html.replace(css_tag, f"<style>{css}</style>", 1)
    html = html.replace(
        js_tag,
        f"<script>window.EMPTY_ROOM_OFFLINE={payload_json};\n{js}</script>",
        1,
    )
    return html


def export_offline_html(
    db_path: Path | str,
    output_path: Path | str,
    web_dir: Path | str = WEB_DIR,
) -> Path:
    """Write a standalone offline HTML snapshot to output_path."""
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(build_offline_html(db_path, web_dir=web_dir), encoding="utf-8")
    return out
