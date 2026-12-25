"""EmptyRoomFinder local Python backend powered by SQLite."""

from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = PACKAGE_DIR.parent
DEFAULT_DB_PATH = PROJECT_ROOT / "data" / "empty_rooms.db"
DEFAULT_SOURCES_DIR = PROJECT_ROOT / "sources"
DEFAULT_SAMPLE_PATH = PROJECT_ROOT / "samples" / "default_schedule.json"
FALLBACK_HTML_PATH = DEFAULT_SAMPLE_PATH
WEB_DIR = PROJECT_ROOT / "web"

__all__ = [
    "PACKAGE_DIR",
    "PROJECT_ROOT",
    "DEFAULT_DB_PATH",
    "DEFAULT_SOURCES_DIR",
    "DEFAULT_SAMPLE_PATH",
    "FALLBACK_HTML_PATH",
    "WEB_DIR",
]
