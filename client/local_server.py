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
from pathlib import Path

import httpx
import uvicorn

from core.paths import DATA_DIR

TUNNEL_BIN = DATA_DIR / ("cloudflared.exe" if os.name == "nt" else "cloudflared")
TUNNEL_URL = "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-windows-amd64.exe"


def start_local_server(port: int = 8765) -> str:
    """Start uvicorn with the full API/panel/bot in a background thread."""
    from core.api import app

    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", access_log=False)
    server = uvicorn.Server(config)
    threading.Thread(target=server.run, daemon=True, name="neterror-local-server").start()

    url = f"http://127.0.0.1:{port}"
    for _ in range(120):
        try:
            if httpx.get(url + "/health", timeout=0.5).status_code == 200:
                return url
        except Exception:
            pass
        time.sleep(0.25)
    raise RuntimeError("Локальный сервер не запустился")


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
