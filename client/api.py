"""Desktop client API wrapper. Token lives in memory only; no secrets on disk."""
from __future__ import annotations

import io
import os
import subprocess
import sys
import zipfile
from pathlib import Path

import httpx

from core.paths import is_frozen
from core.security import get_hwid, normalize_hwid
from client.server_url import SERVER_URL as _BUILTIN_URL

SERVER_URL = (
    os.environ.get("NE_SERVER_URL") or
    ("http://127.0.0.1:8765" if is_frozen() else _BUILTIN_URL)
).rstrip("/")
CACHE_DIR = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "net_error_bot_cache"


def update_available(info: dict) -> bool:
    """True only when a newer release exists AND has a downloadable exe."""
    info = info or {}
    return bool(info.get("update_available") and info.get("exe_url"))


def _write_update_bat(new_exe: Path, target_exe: Path) -> Path:
    """Small Windows updater: waits for our process to exit, replaces the
    running exe, relaunches it. (A running exe cannot overwrite itself.)"""
    bat = new_exe.parent / "apply_update.bat"
    script = (
        "@echo off\r\n"
        "title net_error_bot updater\r\n"
        "for /L %%I in (1,1,30) do (\r\n"
        f'  move /y "{new_exe}" "{target_exe}" >nul 2>&1 && goto moved\r\n'
        "  timeout /t 1 /nobreak >nul\r\n"
        ")\r\n"
        ":moved\r\n"
        f'start "" "{target_exe}"\r\n'
        'del "%~f0"\r\n'
    )
    bat.write_text(script, encoding="utf-8")
    return bat


class ClientAPI:
    def __init__(self, server: str = SERVER_URL):
        self.server = server.rstrip("/")
        self.hwid = get_hwid()
        self.token = ""
        self.user: dict = {}
        self.permissions: dict = {}
        self.http = httpx.Client(timeout=30.0)

    def _headers(self) -> dict:
        return {"X-Auth-Token": self.token, "X-HWID": self.hwid}

    def _req(self, method: str, path: str, **kw) -> dict:
        try:
            r = self.http.request(method, self.server + path, headers=self._headers(), **kw)
            if r.status_code == 401:
                self.token = ""
            return r.json() if "application/json" in r.headers.get("content-type", "") else {"ok": False, "error": r.text[:200]}
        except Exception as e:
            return {"ok": False, "error": f"Нет связи с сервером: {str(e)[:120]}"}

    def login(self, login: str, password: str, bind_hwid: bool = True) -> dict:
        # bind_hwid=True is safe: the server only honors it for the founder
        # account (first-login hardware binding); regular users must be
        # whitelisted by the founder beforehand.
        res = self._req("POST", "/api/auth/login", json={
            "login": login, "password": password, "hwid": self.hwid, "bind_hwid": bind_hwid,
        })
        if res.get("ok"):
            self.token = res["token"]
            self.user = res["user"]
            self.permissions = res["permissions"]
        return res

    def logout(self):
        self._req("POST", "/api/auth/logout")
        self.token = ""
        self.user = {}
        self.permissions = {}
        self.clear_cache()

    def state(self) -> dict:
        return self._req("GET", "/api/state")

    def me(self) -> dict:
        return self._req("GET", "/api/me")

    def ai_chat(self, message: str, history: list | None = None) -> dict:
        return self._req("POST", "/api/ai/chat", json={"message": message, "history": history or []})

    def actions(self) -> dict:
        return self._req("GET", "/api/ai/actions")

    def undo(self, action_id: int = 0) -> dict:
        return self._req("POST", "/api/ai/undo", json={"action_id": action_id})

    def run_action(self, action_type: str, args: dict | None = None) -> dict:
        return self._req("POST", "/api/actions/run", json={"action_type": action_type, "args": args or {}})

    def ai_message(self, base: str, count: int = 3, style: str = "дружелюбно",
                   alphabet: str = "mixed", intensity: float = 0.35) -> dict:
        return self._req("POST", "/api/ai/message", json={
            "base": base, "count": count, "style": style,
            "alphabet": alphabet, "intensity": intensity,
        })

    def get_prompt(self) -> dict:
        return self._req("GET", "/api/prompt")

    def set_prompt(self, prompt: str) -> dict:
        return self._req("POST", "/api/prompt", json={"prompt": prompt})

    def users(self) -> dict:
        return self._req("GET", "/api/users")

    def create_user(self, **kw) -> dict:
        return self._req("POST", "/api/users", json=kw)

    def set_permission(self, user_id: int, feature: str, allowed: bool) -> dict:
        return self._req("POST", f"/api/users/{user_id}/permission", json={"feature": feature, "allowed": allowed})

    def update_user(self, user_id: int, **kw) -> dict:
        return self._req("POST", f"/api/users/{user_id}/update", json=kw)

    def change_password(self, old: str, new: str) -> dict:
        return self._req("POST", "/api/password", json={"old_password": old, "new_password": new})

    def bot_status(self) -> dict:
        return self._req("GET", "/api/bot/status")

    def bot_create(self, display_name: str = "", username: str = "") -> dict:
        return self._req("POST", "/api/bot/create", json={"display_name": display_name, "username": username})

    def bot_auto_replace(self, enabled: bool) -> dict:
        return self._req("POST", "/api/bot/auto-replace", json={"enabled": enabled})

    # --- Telegram accounts (QR / phone login) ---
    def accounts(self) -> dict:
        return self._req("GET", "/api/accounts")

    def qr_start(self) -> dict:
        return self._req("POST", "/api/accounts/qr/start", json={})

    def login_status(self, login_id: str) -> dict:
        return self._req("GET", "/api/accounts/login/status", params={"id": login_id})

    def login_password(self, login_id: str, password: str) -> dict:
        return self._req("POST", "/api/accounts/login/password", json={"id": login_id, "password": password})

    def phone_start(self, phone: str) -> dict:
        return self._req("POST", "/api/accounts/phone/start", json={"phone": phone})

    def login_code(self, login_id: str, code: str) -> dict:
        return self._req("POST", "/api/accounts/login/code", json={"id": login_id, "code": code})

    def delete_account(self, account_id: int) -> dict:
        return self._req("POST", f"/api/accounts/{account_id}/delete", json={})

    def check_account_spam(self, account_id: int) -> dict:
        return self._req("POST", f"/api/accounts/{account_id}/check-spam", json={})

    # --- campaigns & chats ---
    def campaigns(self) -> dict:
        return self._req("GET", "/api/campaigns")

    def chats(self) -> dict:
        return self._req("GET", "/api/chats")

    def create_campaign(self, name: str, handler: str, account_ids: list, texts: list) -> dict:
        return self._req("POST", "/api/campaigns/create", json={
            "name": name, "handler": handler, "account_ids": account_ids, "texts": texts,
        })

    def start_campaign(self, campaign_id: int) -> dict:
        return self._req("POST", f"/api/campaigns/{campaign_id}/start", json={})

    def stop_campaign(self, campaign_id: int) -> dict:
        return self._req("POST", f"/api/campaigns/{campaign_id}/stop", json={})

    # --- self-update (download new exe -> bat replaces it after exit -> relaunch) ---
    def download_update(self, url: str, progress_cb=None) -> Path:
        from core.paths import DATA_DIR

        dest_dir = DATA_DIR / "update"
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / "net_error_bot_new.exe"
        with httpx.stream("GET", url, follow_redirects=True, timeout=180) as r:
            r.raise_for_status()
            total = int(r.headers.get("content-length") or 0)
            done = 0
            with open(dest, "wb") as fh:
                for chunk in r.iter_bytes(128 * 1024):
                    fh.write(chunk)
                    done += len(chunk)
                    if progress_cb is not None:
                        progress_cb(done, total)
        if dest.stat().st_size < 1024 * 1024:
            raise RuntimeError("Скачанный файл слишком маленький — это не exe.")
        return dest

    def apply_update(self, downloaded: Path) -> None:
        if not is_frozen():
            raise RuntimeError("Замена exe работает только в собранной версии (.exe), а не в dev-режиме.")
        target = Path(sys.executable).resolve()
        bat = _write_update_bat(Path(downloaded).resolve(), target)
        flags = 0
        if os.name == "nt":
            flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
        subprocess.Popen([str(bat)], cwd=str(bat.parent), creationflags=flags, close_fds=True)

    def check_update(self) -> dict:
        return self._req("POST", "/api/check-update")

    def download_server_data(self) -> dict:
        """In .exe mode the DB is already local (hidden AppData); server mode pulls a zip."""
        if is_frozen():
            from core.paths import DATA_DIR
            return {"ok": True, "path": str(DATA_DIR), "files": 1}
        try:
            r = self.http.get(self.server + "/api/sync/download", headers=self._headers(), timeout=60)
            if r.status_code != 200:
                return {"ok": False, "error": f"HTTP {r.status_code}"}
            folder = CACHE_DIR / normalize_hwid(self.hwid)
            folder.mkdir(parents=True, exist_ok=True)
            with zipfile.ZipFile(io.BytesIO(r.content)) as z:
                z.extractall(folder)
            return {"ok": True, "path": str(folder), "files": len(z.namelist())}
        except Exception as e:
            return {"ok": False, "error": str(e)[:150]}

    def clear_cache(self):
        import shutil
        if CACHE_DIR.exists():
            shutil.rmtree(CACHE_DIR, ignore_errors=True)
