"""All-in-one local backend: runs the full server INSIDE the .exe process.

No VPS, no domain, no Docker required. Optional free Cloudflare Quick Tunnel
gives an HTTPS link while the .exe is running.
"""
from __future__ import annotations

import os
import re
import subprocess
import threading
import time
import traceback
from datetime import datetime
from pathlib import Path

import httpx
import uvicorn

from core.paths import DATA_DIR

TUNNEL_BIN = DATA_DIR / ("cloudflared.exe" if os.name == "nt" else "cloudflared")
TUNNEL_URL = "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-windows-amd64.exe"


STARTUP_LOG = DATA_DIR / "startup.log"


def log_startup(message: str) -> None:
    """Append a timestamped line to %LOCALAPPDATA%\\net_error_bot\\startup.log (best effort)."""
    try:
        STARTUP_LOG.parent.mkdir(parents=True, exist_ok=True)
        with open(STARTUP_LOG, "a", encoding="utf-8") as fh:
            fh.write(f"[{datetime.now().isoformat(timespec='seconds')}] {message}\n")
    except Exception:
        pass


def _healthy(url: str, timeout: float = 1.0) -> bool:
    try:
        return httpx.get(url + "/health", timeout=timeout).status_code == 200
    except Exception:
        return False


def start_local_server(port: int = 8765, progress=None) -> str:
    """Start uvicorn with the full API/panel/bot in a background thread.

    Never fails silently: the server thread's exception is captured, written
    to startup.log, and re-raised here with the original cause. ``progress``
    (optional callable taking a stage string) drives the GUI splash label.
    """

    def stage(text: str) -> None:
        log_startup(text)
        if progress is not None:
            try:
                progress(text)
            except Exception:
                pass

    url = f"http://127.0.0.1:{port}"
    stage(f"Проверка: нет ли уже запущенного сервера на {port}…")
    if _healthy(url):
        stage("Нашёл уже запущенный сервер — использую его")
        return url

    stage("Инициализация базы данных…")
    try:
        import asyncio

        from core import store

        asyncio.run(store.init_store())
        stage("База данных готова. Загрузка серверных модулей…")
    except Exception as exc:  # noqa: BLE001 - surfaced below with traceback in log
        log_startup("DB init failed:\n" + traceback.format_exc())
        raise RuntimeError(f"Не удалось инициализировать базу данных: {exc!r}. Детали: {STARTUP_LOG}") from exc

    from core.api import app

    stage("Серверные модули загружены. Запуск потока сервера…")
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    # NOTE: uvicorn's default log_config crashes in a windowed exe with
    # ValueError("Unable to configure formatter 'default'") because its
    # DefaultFormatter calls sys.stdout.isatty() and sys.stdout is None
    # without a console. Use plain formatters + a file handler instead.
    log_config = {
        "version": 1,
        "disable_existing_loggers": False,
        "formatters": {"default": {"fmt": "%(levelname)s %(name)s: %(message)s"}},
        "handlers": {
            "default": {
                "class": "logging.FileHandler",
                "formatter": "default",
                "filename": str(DATA_DIR / "server.log"),
            }
        },
        "loggers": {
            "uvicorn": {"handlers": ["default"], "level": "INFO", "propagate": False},
            "uvicorn.access": {"handlers": ["default"], "level": "INFO", "propagate": False},
            "uvicorn.error": {"level": "INFO"},
            "net_error_bot": {"handlers": ["default"], "level": "INFO", "propagate": False},
        },
    }
    config = uvicorn.Config(
        app, host="127.0.0.1", port=port, log_level="warning", access_log=False, log_config=log_config
    )
    server = uvicorn.Server(config)
    errors: list[BaseException] = []

    def runner() -> None:
        try:
            server.run()
        except BaseException as exc:  # noqa: BLE001 - captured for the UI/log
            errors.append(exc)
            log_startup("server thread crashed:\n" + traceback.format_exc())

    thread = threading.Thread(target=runner, daemon=True, name="neterror-local-server")
    thread.start()

    stage("Сервер запущен, жду ответ…")
    deadline = time.time() + 45
    last_report = 0.0
    while time.time() < deadline:
        if _healthy(url, timeout=1.0):
            stage("Сервер готов")
            return url
        if errors:
            raise RuntimeError(f"Встроенный сервер упал при старте: {errors[0]!r}. Детали: {STARTUP_LOG}")
        if not thread.is_alive():
            raise RuntimeError(f"Локальный сервер остановился при старте. Детали: {STARTUP_LOG}")
        if time.time() - last_report >= 5:
            last_report = time.time()
            stage(f"Сервер запущен, жду ответ… поток жив: {thread.is_alive()}")
        time.sleep(0.2)
    raise RuntimeError(f"Локальный сервер не ответил за 45 секунд. Детали: {STARTUP_LOG}")


def ensure_cloudflared() -> Path | None:
    if TUNNEL_BIN.exists():
        return TUNNEL_BIN
    try:
        TUNNEL_BIN.parent.mkdir(parents=True, exist_ok=True)
        with httpx.Client(timeout=30.0, follow_redirects=True) as c:
            r = c.get(TUNNEL_URL)
            r.raise_for_status()
            TUNNEL_BIN.write_bytes(r.content)
        return TUNNEL_BIN
    except Exception as e:
        print("[tunnel] не удалось скачать cloudflared:", e)
        return None


def start_quick_tunnel(port: int = 8765) -> tuple[str, subprocess.Popen | None]:
    """Free temporary HTTPS domain via Cloudflare Quick Tunnel (while exe runs)."""
    import sys
    binary = ensure_cloudflared()
    if not binary:
        return "", None
    try:
        proc = subprocess.Popen(
            [str(binary), "tunnel", "--no-autoupdate", "--url", f"http://127.0.0.1:{port}"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        deadline = time.time() + 25
        while time.time() < deadline and proc.poll() is None:
            line = proc.stdout.readline() if proc.stdout else ""
            m = re.search(r"https://[a-z0-9-]+\.trycloudflare\.com", line)
            if m:
                url = m.group(0)
                threading.Thread(target=_drain, args=(proc,), daemon=True).start()
                return url, proc
    except Exception as e:
        print("[tunnel]", e)
    return "", None


def _drain(proc):
    try:
        for _ in proc.stdout or []:
            pass
    except Exception:
        pass
