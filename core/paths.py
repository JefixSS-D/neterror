"""Paths that work both in normal server mode and inside the PyInstaller .exe.

In .exe mode all runtime data (data.db, sessions, media, license secret) lives
in a hidden per-user AppData folder — NEVER next to the executable.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def resource_path(rel: str) -> Path:
    """Read-only bundled resources (templates, static, VERSION)."""
    if is_frozen():
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent)) / rel
    return Path(os.getcwd()) / rel


def app_data_dir() -> Path:
    if os.environ.get("NE_DATA_DIR"):
        return Path(os.environ["NE_DATA_DIR"]).expanduser()
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "net_error_bot"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "net_error_bot"
    return Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "net_error_bot"


DATA_DIR = app_data_dir()

if is_frozen():
    DB_PATH = str(DATA_DIR / "data.db")
    SESSIONS_DIR = str(DATA_DIR / "sessions")
    MEDIA_DIR = str(DATA_DIR / "media")
    SECRET_FILE = DATA_DIR / "runtime" / "license.secret"
else:
    DB_PATH = os.environ.get("NE_DB_PATH", "data.db")
    SESSIONS_DIR = os.environ.get("NE_SESSIONS_DIR", "sessions")
    MEDIA_DIR = os.environ.get("NE_MEDIA_DIR", "media")
    SECRET_FILE = Path(os.environ.get("LICENSE_SECRET_FILE", str(DATA_DIR / "runtime" / "license.secret")))

for _p in (Path(DB_PATH).parent, Path(SESSIONS_DIR), Path(MEDIA_DIR), SECRET_FILE.parent):
    try:
        _p.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass


def resolve_session_path(raw) -> str:
    """Normalize an account session reference stored in the DB.

    QR/phone logins (core.tg_accounts) store ABSOLUTE paths under
    SESSIONS_DIR; legacy rows may store a bare name or 'sessions/<name>'.
    Always resolve against the real SESSIONS_DIR — never blindly prepend
    'sessions/' to an absolute path (that bug made spam-check / warmup /
    sender open empty sessions and silently fail)."""
    p = str(raw or "").strip()
    if os.path.isabs(p):
        return p
    name = p[len("sessions/"):] if p.startswith("sessions/") else p
    return str(Path(SESSIONS_DIR) / name)
