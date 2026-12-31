"""Auto-update check via GitHub Releases (runs on every startup + manual button)."""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

import httpx

from core.paths import resource_path

VERSION_FILE = resource_path("VERSION")
CURRENT_VERSION = VERSION_FILE.read_text(encoding="utf-8").strip() if VERSION_FILE.exists() else "1.0.0"
REPO = os.environ.get("UPDATE_REPO", "JefixSS-D/neterror")


def parse_version(v: str) -> tuple[int, ...]:
    nums = [int(x) for x in re.findall(r"\d+", v or "")]
    return tuple(nums[:4]) or (0,)


async def check_update(force: bool = False) -> dict:
    """Return latest release info, whether an update exists, and download URLs."""
    url = f"https://api.github.com/repos/{REPO}/releases/latest"
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            r = await client.get(url, headers={"Accept": "application/vnd.github+json"})
            if r.status_code == 404:
                return {"current": CURRENT_VERSION, "update_available": False,
                        "latest": CURRENT_VERSION, "exe_url": "", "notes": "Релизов пока нет"}
            r.raise_for_status()
            data = r.json()
        latest = str(data.get("tag_name") or data.get("name") or CURRENT_VERSION).lstrip("v")
        exe_url = ""
        fallback_url = ""
        for asset in data.get("assets", []):
            name = (asset.get("name") or "").lower()
            if name == "net_error_bot.exe":
                exe_url = asset.get("browser_download_url", "")
                break
            if name.endswith(".exe") and not fallback_url:
                fallback_url = asset.get("browser_download_url", "")
        exe_url = exe_url or fallback_url
        available = parse_version(latest) > parse_version(CURRENT_VERSION)
        return {
            "current": CURRENT_VERSION,
            "latest": latest,
            "update_available": available,
            "exe_url": exe_url,
            "release_url": data.get("html_url", f"https://github.com/{REPO}/releases"),
            "notes": (data.get("body") or "")[:1500],
        }
    except Exception as e:
        return {"current": CURRENT_VERSION, "latest": CURRENT_VERSION,
                "update_available": False, "exe_url": "", "error": str(e)[:200]}
