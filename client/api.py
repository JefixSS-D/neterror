"""Desktop client API wrapper.

The session token (no password!) is remembered on disk in AppData
(client_auth.json) so the exe can log in silently on the next start.
The server only accepts that resume from the same IP as the password
login; from another IP it burns the token and asks for the password.
"""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path

import httpx

from core import paths as _paths
from core.paths import is_frozen
from core.security import get_hwid, normalize_hwid
from client.server_url import SERVER_URL as _BUILTIN_URL

SERVER_URL = (
    os.environ.get("NE_SERVER_URL") or
    ("http://127.0.0.1:8765" if is_frozen() else _BUILTIN_URL)
).rstrip("/")
CACHE_DIR = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "net_error_bot_cache"


def plan_bulk_assign(accounts: list, proxies: list) -> list:
    """Pairs (proxy_id, account_id): every account WITHOUT a proxy gets the
    next free proxy from the pool, in pool order. Pure logic — the GUI just
    executes the returned pairs (so a new login never leaks the home IP)."""
    have = {int(p["account_id"]) for p in proxies if p.get("account_id")}
    free = [int(p["id"]) for p in proxies if not p.get("account_id")]
    pairs, fi = [], 0
    for a in accounts:
        aid = int(a["id"])
        if aid in have or fi >= len(free):
            continue
        pairs.append((free[fi], aid))
        fi += 1
    return pairs


def update_available(info: dict) -> bool:
    """True only when a newer release exists AND has a downloadable exe."""
    info = info or {}
    return bool(info.get("update_available") and info.get("exe_url"))


def _verify_downloaded(path: Path, expected_total: int = 0) -> None:
    """Sanity-check the downloaded exe before the updater touches the
    currently installed one: full size (when known) and MZ header."""
    size = path.stat().st_size
    if size < 1024 * 1024:
        raise RuntimeError("Скачанный файл слишком маленький — это не exe.")
    if expected_total and size != expected_total:
        raise RuntimeError(
            f"Скачивание оборвалось: получено {size // 1048576} МБ из "
            f"{expected_total // 1048576} МБ. Нажми обновление ещё раз."
        )
    with open(path, "rb") as fh:
        if fh.read(2) != b"MZ":
            raise RuntimeError("Скачанный файл не является exe (нет MZ-заголовка).")


def _desktop_dirs() -> list:
    """Real Desktop folders: registry User Shell Folders first (covers
    OneDrive-redirected desktops), then ~/Desktop, then OneDrive Desktop."""
    dirs = []
    if os.name == "nt":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders") as key:
                val = os.path.expandvars(winreg.QueryValueEx(key, "Desktop")[0] or "")
            if val:
                dirs.append(Path(val))
        except Exception:
            pass
    for cand in (Path.home() / "Desktop", Path.home() / "OneDrive" / "Desktop"):
        if cand.exists():
            dirs.append(cand)
    out, seen = [], set()
    for d in dirs:
        try:
            key = str(d.resolve()).lower()
        except Exception:
            key = str(d).lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(d)
    return out


def _extra_desktop_exes(target: Path) -> list:
    """Existing net_error*.exe copies sitting on the Desktop, other than the
    currently running exe. The updater refreshes these too — otherwise
    launching the Desktop copy after an update triggered from Downloads /
    AppData starts the OLD build and the user thinks the update vanished."""
    target = Path(target)
    try:
        target_key = str(target.resolve()).lower()
    except Exception:
        target_key = str(target).lower()
    tname = target.name.lower()
    out, seen = [], set()
    for d in _desktop_dirs():
        try:
            entries = list(d.glob("*.exe"))
        except Exception:
            continue
        for p in entries:
            n = p.name.lower()
            if not n.startswith("net_error") or n == "net_error_bot_new.exe":
                continue
            if "console" in n and "console" not in tname:
                continue  # never overwrite the console build with the windowed one
            try:
                key = str(p.resolve()).lower()
            except Exception:
                key = str(p).lower()
            if key == target_key or key in seen:
                continue
            seen.add(key)
            out.append(p)
    return out


def _install_copies(src: Path, dests, skip=()) -> None:
    """Best-effort immediate copies of the fresh exe (unlocked files only —
    a running exe stays locked, the bat replaces it after exit). Results are
    appended to install.log next to the download for diagnostics."""
    import shutil

    skip_keys = set()
    for s in skip or ():
        try:
            skip_keys.add(str(Path(s).resolve()).lower())
        except Exception:
            pass
    log = []
    for d in dests:
        d = Path(d)
        try:
            if str(d.resolve()).lower() in skip_keys:
                continue
            d.parent.mkdir(parents=True, exist_ok=True)
            tmp = str(d) + ".newtmp"
            shutil.copyfile(src, tmp)
            os.replace(tmp, d)
            log.append(f"installed OK {d}")
        except Exception as e:
            log.append(f"install skip {d}: {e}")
    try:
        (Path(src).parent / "install.log").write_text("\n".join(log) + "\n", encoding="utf-8")
    except Exception:
        pass


def _ps_run(script: str, timeout: int = 25) -> str:
    """Run a hidden PowerShell snippet; return stdout ('' on any failure)."""
    if os.name != "nt":
        return ""
    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                            "-Command", script], capture_output=True, timeout=timeout,
                           creationflags=flags)
        return r.stdout.decode("utf-8", "replace")
    except Exception:
        return ""


def _shortcut_targets() -> list:
    """Target paths of *.lnk shortcuts sitting on the Desktop (Windows)."""
    ps = ("$OutputEncoding=[Console]::OutputEncoding=[Text.Encoding]::UTF8;"
          "$s=New-Object -COM WScript.Shell;"
          "$d=[Environment]::GetFolderPath('Desktop');"
          "Get-ChildItem -Path $d -Filter *.lnk -ErrorAction SilentlyContinue | ForEach-Object {"
          " $t=$s.CreateShortcut($_.FullName).TargetPath; if($t){ Write-Output $t } }")
    return [ln.strip() for ln in _ps_run(ps).splitlines() if ln.strip()]


def _ensure_desktop_shortcut(canonical: Path) -> None:
    """Point every net_error Desktop shortcut at the canonical exe and make
    sure a «NetError» shortcut exists — double-clicking the Desktop icon must
    always launch the fresh build, wherever the old file used to live."""
    tgt = str(canonical).replace("'", "''")
    ps = ("$OutputEncoding=[Console]::OutputEncoding=[Text.Encoding]::UTF8;"
          "$s=New-Object -COM WScript.Shell;"
          f"$t='{tgt}';"
          "$d=[Environment]::GetFolderPath('Desktop');"
          "Get-ChildItem -Path $d -Filter *.lnk -ErrorAction SilentlyContinue | ForEach-Object {"
          " $sc=$s.CreateShortcut($_.FullName);"
          " if([IO.Path]::GetFileName($sc.TargetPath) -like 'net_error*')"
          "{ $sc.TargetPath=$t; $sc.WorkingDirectory=[IO.Path]::GetDirectoryName($t); $sc.Save() } };"
          "$main=Join-Path $d 'NetError.lnk';"
          "if(-not (Test-Path $main)){ $sc=$s.CreateShortcut($main); $sc.TargetPath=$t;"
          " $sc.WorkingDirectory=[IO.Path]::GetDirectoryName($t); $sc.Save() }")
    _ps_run(ps)


def _write_update_bat(new_exe: Path, target_exe: Path, extra_exes=(), relaunch_exe=None) -> Path:
    """Small Windows updater (hidden console, log next to the bat).

    Sequence:
    1. taskkill the previous instance so the exe file unlocks;
    2. copy the new exe NEXT TO the target ('<target>.new', same folder)
       and verify the copied size matches the download byte-for-byte;
    3. rename it over the target (same-folder rename = atomic);
    4. relaunch with TEMP pointed at a fresh app-owned folder so the
       onefile extraction never races %TEMP% cleaners / AV leftovers.
    If the in-place replace still fails (file locked by AV scan), fall back
    to running the downloaded copy directly instead of a half-replaced
    target.

    IMPORTANT cmd pitfalls avoided (both bit us in v1.0.11-v1.0.14):
    - `if cond timeout ... & goto loop` — the `&` BREAKS the conditional,
      so the goto ran unconditionally and the retry loop was INFINITE
      (fallback never reached; user had to kill the cmd window). Retry
      blocks below use parenthesized `if ... ( ... goto ... )` instead.
    - Launching the bat DETACHED made every helper exe (timeout.exe etc.)
      flash its own console window. apply_update() now uses
      CREATE_NO_WINDOW so the whole process tree stays invisible.
    """
    bat = new_exe.parent / "apply_update.bat"
    tmp_new = str(target_exe) + ".new"
    lines = [
        "@echo off",
        'set "LOG=%~dp0update.log"',
        'if "%LOCALAPPDATA%"=="" goto notemp',
        'set "TEMP=%LOCALAPPDATA%\\net_error_bot\\pyi_temp"',
        'set "TMP=%LOCALAPPDATA%\\net_error_bot\\pyi_temp"',
        'if not exist "%TEMP%" mkdir "%TEMP%"',
        ":notemp",
        f'taskkill /IM "{target_exe.name}" /F >nul 2>&1',
        f'set "SRC={new_exe}"',
        f'set "DST={target_exe}"',
        f'set "TMPNEW={tmp_new}"',
        'echo updater start: %SRC% -> %DST% >> "%LOG%"',
        "set /A N=0",
        ":copyloop",
        "set /A N+=1",
        'copy /y "%SRC%" "%TMPNEW%" >nul 2>&1',
        'set "SS=0"',
        'for %%F in ("%SRC%") do set "SS=%%~zF"',
        'set "DS=0"',
        'for %%F in ("%TMPNEW%") do set "DS=%%~zF"',
        'if "%SS%"=="%DS%" if not "%SS%"=="0" goto verok',
        "if %N% LSS 20 (",
        "  timeout /t 1 /nobreak >nul",
        "  goto copyloop",
        ")",
        'echo updater: copy FAILED after retries SS=%SS% DS=%DS% >> "%LOG%"',
        "goto fallback",
        ":verok",
        "set /A N=0",
        ":moveloop",
        "set /A N+=1",
        'move /y "%TMPNEW%" "%DST%" >nul 2>&1 && goto moved',
        "if %N% LSS 90 (",
        "  timeout /t 1 /nobreak >nul",
        "  goto moveloop",
        ")",
        'echo updater: replace FAILED after retries >> "%LOG%"',
        "goto fallback",
        ":moved",
        'echo updater: replaced OK >> "%LOG%"',
        "timeout /t 2 /nobreak >nul",
        'start "" "%DST%"',
        "goto done",
        ":fallback",
        'if not exist "%SRC%" goto done',
        'echo updater: fallback - starting downloaded copy >> "%LOG%"',
        'start "" "%SRC%"',
        ":done",
        'del "%~f0"',
        "",
    ]
    if relaunch_exe:
        # Relaunch the canonical copy (kept in AppData) instead of the file
        # that was just replaced in place — guarantees the NEW build starts
        # even when the launched file lived somewhere exotic (shortcut etc).
        lines = [('start "" "%RUN%"' if l == 'start "" "%DST%"' else l) for l in lines]
        di = lines.index(f'set "DST={target_exe}"') + 1
        lines.insert(di, f'set "RUN={relaunch_exe}"')
    extras = [Path(p) for p in (extra_exes or [])]
    if extras:
        # Refresh other copies (e.g. the exe on the Desktop) right after the
        # download is verified, BEFORE the main replace — so even a failed
        # in-place replace still leaves the Desktop copy up to date.
        block = []
        for i, extra in enumerate(extras, 1):
            block += [
                f'set "EXTRA{i}={extra}"',
                f'set "ES{i}=0"',
                f"set /A M{i}=0",
                f":xloop{i}",
                f"set /A M{i}+=1",
                f'copy /y "%SRC%" "%EXTRA{i}%" >nul 2>&1',
                f'for %%F in ("%EXTRA{i}%") do set "ES{i}=%%~zF"',
                f'if "%SS%"=="%ES{i}%" if not "%ES{i}"=="0" goto xok{i}',
                f"if %M{i}% LSS 20 (",
                "  timeout /t 1 /nobreak >nul",
                f"  goto xloop{i}",
                ")",
                f'echo updater: desktop copy FAILED %EXTRA{i}% >> "%LOG%"',
                f"goto xnext{i}",
                f":xok{i}",
                f'echo updater: desktop copy OK %EXTRA{i}% >> "%LOG%"',
                f":xnext{i}",
            ]
        idx = lines.index(":verok") + 1
        lines[idx:idx] = block
    bat.write_text("\r\n".join(lines), encoding="utf-8")
    return bat


def _session_file() -> Path:
    return Path(_paths.DATA_DIR) / "client_auth.json"


class ClientAPI:
    def __init__(self, server: str = SERVER_URL):
        self.server = server.rstrip("/")
        self.hwid = get_hwid()
        self.token = ""
        self.user: dict = {}
        self.permissions: dict = {}
        # Short default timeout: a hung server must never freeze the GUI
        # for 30s. Long operations (AI chat, spam check, sync) override it.
        self.http = httpx.Client(timeout=15.0)

    def _headers(self) -> dict:
        return {"X-Auth-Token": self.token, "X-HWID": self.hwid}

    def _req(self, method: str, path: str, **kw) -> dict:
        try:
            r = self.http.request(method, self.server + path, headers=self._headers(), **kw)
            if r.status_code == 401:
                self.token = ""
            if "application/json" in r.headers.get("content-type", ""):
                try:
                    return r.json()
                except Exception:
                    pass
            text = (r.text or "").strip()
            if r.status_code >= 500:
                if text == "Internal Server Error" or not text:
                    text = "Внутренняя ошибка сервера (500). Трейс — в server.log в AppData."
                return {"ok": False, "error": f"Ошибка сервера ({r.status_code}): {text[:180]}"}
            return {"ok": False, "error": text[:200] or f"HTTP {r.status_code}"}
        except Exception as e:
            return {"ok": False, "error": f"Нет связи с сервером: {str(e)[:120]}"}

    # --- remembered session (silent re-login without password) ---
    def save_session(self) -> None:
        if not (self.token and self.user):
            return
        try:
            _session_file().parent.mkdir(parents=True, exist_ok=True)
            _session_file().write_text(json.dumps({
                "login": self.user.get("login", ""),
                "token": self.token,
                "server": self.server,
                "hwid": self.hwid,
            }), encoding="utf-8")
        except Exception:
            pass  # remembering is best-effort; password login still works

    def load_session(self) -> dict:
        try:
            data = json.loads(_session_file().read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def clear_session(self) -> None:
        try:
            _session_file().unlink(missing_ok=True)  # type: ignore[call-arg]
        except Exception:
            pass

    # --- local client preferences (autologin, window tabs, banner...) ---
    def _prefs_file(self) -> Path:
        return Path(_paths.DATA_DIR) / "client_prefs.json"

    def get_pref(self, key: str, default=None):
        try:
            data = json.loads(self._prefs_file().read_text(encoding="utf-8"))
            return data.get(key, default) if isinstance(data, dict) else default
        except Exception:
            return default

    def set_pref(self, key: str, value) -> None:
        p = self._prefs_file()
        try:
            data = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
            if not isinstance(data, dict):
                data = {}
        except Exception:
            data = {}
        data[key] = value
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass

    def token_login(self) -> dict:
        """Resume the saved session without asking for the password.

        The server accepts it only from the same IP as the password login
        and returns a ROTATED token, which we persist. From another IP the
        server burns the token (code 'ip_changed') — the caller must then
        show the password form."""
        if self.get_pref("autologin", True) is False:
            return {"ok": False, "code": "disabled",
                    "error": "Автовход отключён в настройках («⚙️ Настройки» → Защита)"}
        sess = self.load_session()
        saved_server = (sess.get("server") or "").rstrip("/")
        if not sess.get("token") or (saved_server and saved_server != self.server):
            return {"ok": False, "code": "no_session", "error": "Нет сохранённого входа"}
        res = self._req("POST", "/api/auth/token-login", json={
            "token": sess["token"], "hwid": self.hwid,
        })
        if res.get("ok") and res.get("token"):
            self.token = res["token"]
            self.user = res.get("user") or {}
            self.permissions = res.get("permissions") or {}
            self.save_session()
        elif res.get("code") in ("ip_changed", "invalid"):
            self.clear_session()
        return res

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
            self.save_session()
        return res

    def logout(self):
        self.clear_session()
        self._req("POST", "/api/auth/logout")
        self.token = ""
        self.user = {}
        self.permissions = {}
        self.clear_cache()

    def state(self) -> dict:
        return self._req("GET", "/api/state", timeout=8)

    def me(self) -> dict:
        return self._req("GET", "/api/me", timeout=15)

    def ai_chat(self, message: str, history: list | None = None) -> dict:
        return self._req("POST", "/api/ai/chat", json={"message": message, "history": history or []}, timeout=120)

    def warmup_status(self) -> dict:
        return self._req("GET", "/api/warmup/status", timeout=15)

    def warmup_start(self, account_id: int | None = None) -> dict:
        return self._req("POST", "/api/warmup/start", json={"account_id": account_id}, timeout=20)

    def warmup_control(self, account_id: int, action: str) -> dict:
        return self._req("POST", "/api/warmup/control",
                         json={"account_id": int(account_id), "action": action}, timeout=20)

    def account_relogin(self, account_id: int) -> dict:
        return self._req("POST", f"/api/accounts/{int(account_id)}/relogin", json={}, timeout=30)

    # --- ИИ-переписка аккаунта (текст + картинка + промпт) ---
    def aichat_settings(self, account_id: int) -> dict:
        return self._req("GET", f"/api/aichat/settings?account_id={int(account_id)}", timeout=15)

    def aichat_save(self, account_id: int, config: dict) -> dict:
        return self._req("POST", "/api/aichat/settings",
                         json={"account_id": int(account_id), "config": config}, timeout=20)

    def aichat_upload_image(self, account_id: int, filename: str, data_b64: str) -> dict:
        return self._req("POST", "/api/aichat/image",
                         json={"account_id": int(account_id), "filename": filename, "data_base64": data_b64},
                         timeout=60)

    def aichat_send(self, account_id: int, target: str) -> dict:
        return self._req("POST", "/api/aichat/send",
                         json={"account_id": int(account_id), "target": target}, timeout=120)

    def aichat_reply(self, account_id: int, message: str, history: list | None = None) -> dict:
        return self._req("POST", "/api/aichat/reply",
                         json={"account_id": int(account_id), "message": message, "history": history or []},
                         timeout=120)

    # --- Мониторинг аккаунтов / переписок / логов ---
    def monitor_accounts(self) -> dict:
        return self._req("GET", "/api/monitor/accounts", timeout=20)

    def monitor_conversations(self, account_id: int | None = None) -> dict:
        q = f"?account_id={int(account_id)}" if account_id else ""
        return self._req("GET", f"/api/monitor/conversations{q}", timeout=20)

    def monitor_thread(self, account_id: int, user_id: str) -> dict:
        return self._req("GET", f"/api/monitor/thread?account_id={int(account_id or 0)}&user_id={user_id}", timeout=20)

    def monitor_set_stage(self, account_id: int, user_id: str, stage: str) -> dict:
        return self._req("POST", "/api/monitor/stage",
                         json={"account_id": int(account_id or 0), "user_id": str(user_id), "stage": stage},
                         timeout=15)

    def monitor_logs(self, kind: str = "all", account_id: int | None = None, limit: int = 80) -> dict:
        q = f"?kind={kind}&limit={int(limit)}" + (f"&account_id={int(account_id)}" if account_id else "")
        return self._req("GET", f"/api/monitor/logs{q}", timeout=20)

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
        return self._req("POST", "/api/password", json={"old_password": old, "new_password": new}, timeout=20)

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
        # Live @SpamBot dialogue on the server can take ~10-30s; the default
        # 30s client timeout is too tight, so wait up to 2 minutes.
        return self._req("POST", f"/api/accounts/{account_id}/check-spam", json={}, timeout=120)

    # --- campaigns & chats ---
    def campaigns(self) -> dict:
        return self._req("GET", "/api/campaigns")

    def chats(self) -> dict:
        return self._req("GET", "/api/chats")

    def create_campaign(self, name: str, handler: str, account_ids: list, texts: list, translit: int = 0) -> dict:
        return self._req("POST", "/api/campaigns/create", json={
            "name": name, "handler": handler, "account_ids": account_ids, "texts": texts,
            "translit": int(translit or 0),
        })

    def mail_texts(self) -> dict:
        return self._req("GET", "/api/campaigns/texts", timeout=20)

    def campaign_test_send(self, account_id: int, target: str, text: str, translit: int = 0) -> dict:
        return self._req("POST", "/api/campaigns/test-send", json={
            "account_id": int(account_id or 0), "target": target, "text": text,
            "translit": int(translit or 0),
        }, timeout=60)

    # --- proxies (per-account MTProto/SOCKS5) ---
    def proxies_list(self) -> dict:
        return self._req("GET", "/api/proxies", timeout=20)

    def proxy_add(self, data: dict) -> dict:
        return self._req("POST", "/api/proxies/add", json=data, timeout=20)

    def proxy_delete(self, proxy_id: int) -> dict:
        return self._req("POST", "/api/proxies/delete", json={"id": int(proxy_id)}, timeout=20)

    def proxy_assign(self, proxy_id: int, account_id: int) -> dict:
        return self._req("POST", "/api/proxies/assign",
                         json={"id": int(proxy_id), "account_id": int(account_id or 0)}, timeout=20)

    def proxy_check(self, proxy_id: int | None = None) -> dict:
        return self._req("POST", "/api/proxies/check",
                         json={"id": int(proxy_id) if proxy_id else None}, timeout=180)

    def proxy_parse_site(self, url: str) -> dict:
        return self._req("POST", "/api/proxies/parse", json={"url": url}, timeout=120)

    def proxy_add_link(self, link: str) -> dict:
        return self._req("POST", "/api/proxies/add-link", json={"link": link}, timeout=30)

    def proxy_qr_add(self, image_b64: str) -> dict:
        return self._req("POST", "/api/proxies/qr-add", json={"image_b64": image_b64}, timeout=60)

    def proxy_refresh_tgproxy(self) -> dict:
        return self._req("POST", "/api/proxies/refresh-tgproxy", json={}, timeout=120)

    # --- monitor live chats (all dialogs: send/edit/delete) ---
    def monitor_dialogs(self, account_id: int, limit: int = 80) -> dict:
        return self._req("GET", f"/api/monitor/dialogs?account_id={int(account_id or 0)}&limit={int(limit)}", timeout=90)

    def monitor_chat(self, account_id: int, peer_id: int, limit: int = 60) -> dict:
        return self._req("GET", f"/api/monitor/chat?account_id={int(account_id or 0)}&peer_id={int(peer_id or 0)}&limit={int(limit)}", timeout=90)

    def monitor_send(self, account_id: int, peer_id: int, text: str) -> dict:
        return self._req("POST", "/api/monitor/chat/send",
                         json={"account_id": int(account_id or 0), "peer_id": int(peer_id or 0), "text": text}, timeout=60)

    def monitor_edit(self, account_id: int, peer_id: int, message_id: int, text: str) -> dict:
        return self._req("POST", "/api/monitor/chat/edit",
                         json={"account_id": int(account_id or 0), "peer_id": int(peer_id or 0),
                               "message_id": int(message_id or 0), "text": text}, timeout=60)

    def monitor_delete(self, account_id: int, peer_id: int, message_ids: list) -> dict:
        return self._req("POST", "/api/monitor/chat/delete",
                         json={"account_id": int(account_id or 0), "peer_id": int(peer_id or 0),
                               "message_ids": [int(x) for x in message_ids]}, timeout=60)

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
        _verify_downloaded(dest, total)
        try:
            # Strip the "downloaded from the internet" mark (Zone.Identifier
            # ADS) if present — otherwise Windows SmartScreen nags on every
            # update. Files fetched by the app itself normally have none.
            dest.with_name(dest.name + ":Zone.Identifier").unlink(missing_ok=True)
        except Exception:
            pass
        return dest

    def apply_update(self, downloaded: Path) -> None:
        if not is_frozen():
            raise RuntimeError("Замена exe работает только в собранной версии (.exe), а не в dev-режиме.")
        from core.paths import DATA_DIR

        downloaded = Path(downloaded).resolve()
        target = Path(sys.executable).resolve()
        canonical = (DATA_DIR / "net_error_bot.exe").resolve()
        extras = list(_extra_desktop_exes(target))
        seen = {str(target).lower(), str(canonical).lower()}
        try:
            seen.add(str(target.resolve()).lower())
            seen.add(str(canonical.resolve()).lower())
        except Exception:
            pass
        # Files that Desktop shortcuts point at (old Downloads copies etc.)
        for raw in _shortcut_targets():
            rp = Path(raw)
            if rp.suffix.lower() != ".exe" or not rp.name.lower().startswith("net_error"):
                continue
            try:
                key = str(rp.resolve()).lower()
            except Exception:
                key = str(rp).lower()
            if key in seen:
                continue
            seen.add(key)
            extras.append(rp)
        if str(canonical) not in seen:
            extras.append(canonical)
        # 1) Immediate Python-side copies to everything that is not locked
        #    (canonical AppData copy, Desktop files, shortcut targets).
        _install_copies(downloaded, [canonical] + extras, skip={target})
        # 2) Desktop shortcuts -> canonical fresh exe (+ create «NetError»).
        _ensure_desktop_shortcut(canonical)
        # 3) Bat replaces the RUNNING exe after exit, refreshes all extras,
        #    then relaunches the canonical copy.
        bat = _write_update_bat(downloaded, target, extras,
                                relaunch_exe=canonical if canonical.exists() else None)
        flags = 0
        if os.name == "nt":
            # CREATE_NO_WINDOW: the bat AND its helper exes (timeout etc.)
            # run without any flashing console windows. (The previous
            # DETACHED_PROCESS flags made a cmd window blink on every
            # retry iteration.)
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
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
