"""Telegram account logins for the exe GUI: QR-code flow + phone/code fallback.

Pending logins live in memory (keyed by a random id the GUI polls). On
success the account is saved through the legacy ``database.save_account``
and the Telethon session stays in SESSIONS_DIR (AppData in exe mode).
"""
from __future__ import annotations

import asyncio
import time
import uuid
from pathlib import Path

from telethon import TelegramClient
from telethon.errors import PhoneCodeInvalidError, SessionPasswordNeededError

import database as legacy_db
from core.paths import SESSIONS_DIR

PENDING: dict[str, dict] = {}
PENDING_TTL = 600  # seconds


def _make_client(session_file: str, api_id: int, api_hash: str, proxy_row: dict) -> TelegramClient:
    """Login client — STRICT proxy policy: a direct login is impossible."""
    from core import proxies as _proxies

    if not proxy_row:
        raise _proxies.ProxyRequiredError("⛔ Вход без прокси запрещён — сначала назначь рабочий прокси аккаунту.")
    return TelegramClient(session_file, int(api_id), api_hash, **_proxies.telethon_kwargs(proxy_row))


async def _account_id_by_phone(phone: str):
    try:
        async with legacy_db.aiosqlite.connect(legacy_db.DB_PATH) as c:
            c.row_factory = legacy_db.aiosqlite.Row
            cur = await c.execute("SELECT id FROM accounts WHERE phone=?", (phone,))
            r = await cur.fetchone()
            return int(r["id"]) if r else None
    except Exception:
        return None


async def _cfg() -> tuple[int, str]:
    cfg = await legacy_db.get_all_settings()
    api_id = str(cfg.get("api_id") or "").strip()
    api_hash = str(cfg.get("api_hash") or "").strip()
    if not api_id.isdigit() or not api_hash or api_id == "1234567":
        raise ValueError(
            "Не настроены api_id/api_hash для входа в Telegram. "
            "Заполни их во вкладке «⚙️ Настройки» → Telegram в exe (значения — с my.telegram.org)."
        )
    return int(api_id), api_hash


async def _disconnect(entry: dict) -> None:
    try:
        await entry["client"].disconnect()
    except Exception:
        pass


async def _prune() -> None:
    now = time.time()
    for login_id in list(PENDING):
        entry = PENDING[login_id]
        if now - entry["created"] > PENDING_TTL and entry["status"] not in ("done", "error", "expired"):
            PENDING.pop(login_id, None)
            if entry.get("task"):
                entry["task"].cancel()
            await _disconnect(entry)


def _public(entry: dict) -> dict:
    return {
        "id": entry["id"],
        "type": entry["type"],
        "status": entry["status"],
        "url": entry.get("url"),
        "expires": entry.get("expires"),
        "error": entry.get("error"),
        "phone": entry.get("phone"),
        "result_phone": entry.get("result_phone"),
    }


async def _finish(entry: dict) -> None:
    client = entry["client"]
    me = await client.get_me()
    phone = getattr(me, "phone", None) or entry.get("phone") or str(getattr(me, "id", ""))
    await legacy_db.save_account(phone, entry["session_file"])
    try:
        # Pin the proxy this login came through + clear the home-IP risk:
        # the session was created via proxy, so Telegram saw the proxy IP.
        from core import proxies as _proxies

        acc_id = entry.get("account_id") or await _account_id_by_phone(phone)
        if acc_id:
            if entry.get("proxy_id"):
                await _proxies.assign_proxy(int(entry["proxy_id"]), int(acc_id))
            async with legacy_db.aiosqlite.connect(legacy_db.DB_PATH) as c:
                await c.execute(
                    "UPDATE accounts SET session_file=?, direct_ip_risk=0 WHERE id=?",
                    (entry["session_file"], int(acc_id)),
                )
                await c.commit()
    except Exception:
        pass
    await _disconnect(entry)
    entry["status"] = "done"
    entry["result_phone"] = phone
    entry["error"] = None


async def _qr_loop(entry: dict) -> None:
    client = entry["client"]
    qr = entry.pop("qr_obj")
    try:
        for attempt in range(12):
            entry["url"] = qr.url
            exp = getattr(qr, "expires", None)
            entry["expires"] = exp.isoformat() if exp is not None else None
            entry["status"] = "waiting_qr"
            try:
                await qr.wait()
                break
            except asyncio.TimeoutError:
                if attempt >= 11:
                    entry["status"] = "expired"
                    entry["error"] = "QR-код истёк. Нажми кнопку входа по QR ещё раз."
                    await _disconnect(entry)
                    return
                qr = await client.qr_login()  # fresh token for the GUI to re-render
        await _finish(entry)
    except SessionPasswordNeededError:
        entry["status"] = "password_required"
        entry["error"] = None
    except asyncio.CancelledError:
        await _disconnect(entry)
        raise
    except Exception as e:  # noqa: BLE001 - surfaced to the GUI via status
        entry["status"] = "error"
        entry["error"] = str(e)[:300]
        await _disconnect(entry)


async def start_qr() -> dict:
    await _prune()
    api_id, api_hash = await _cfg()
    Path(SESSIONS_DIR).mkdir(parents=True, exist_ok=True)
    session_file = str(Path(SESSIONS_DIR) / f"acc_qr_{int(time.time())}")
    from core import proxies as _proxies

    proxy_row = await _proxies.reserve_free_proxy()
    client = _make_client(session_file, api_id, api_hash, proxy_row)
    await client.connect()
    qr = await client.qr_login()
    entry = {
        "id": uuid.uuid4().hex,
        "type": "qr",
        "client": client,
        "session_file": session_file,
        "phone": None,
        "phone_code_hash": None,
        "status": "waiting_qr",
        "url": qr.url,
        "expires": qr.expires.isoformat() if getattr(qr, "expires", None) else None,
        "error": None,
        "result_phone": None,
        "created": time.time(),
        "qr_obj": qr,
        "task": None,
        "proxy_id": proxy_row["id"],
        "account_id": None,
    }
    entry["task"] = asyncio.create_task(_qr_loop(entry))
    PENDING[entry["id"]] = entry
    return _public(entry)


async def start_phone(phone: str) -> dict:
    await _prune()
    phone = phone.strip()
    if phone and not phone.startswith("+"):
        phone = "+" + phone
    if not phone or len(phone) < 7:
        raise ValueError("Введи номер телефона в международном формате, например +375291234567")
    api_id, api_hash = await _cfg()
    Path(SESSIONS_DIR).mkdir(parents=True, exist_ok=True)
    safe_name = phone.replace("+", "").replace(" ", "").replace("-", "")
    session_file = str(Path(SESSIONS_DIR) / f"acc_{safe_name}")
    from core import proxies as _proxies

    _acc_id = await _account_id_by_phone(phone)
    proxy_row = await (_proxies.ensure_account_proxy(_acc_id) if _acc_id else _proxies.reserve_free_proxy())
    client = _make_client(session_file, api_id, api_hash, proxy_row)
    await client.connect()
    sent = await client.send_code_request(phone)
    entry = {
        "id": uuid.uuid4().hex,
        "type": "phone",
        "client": client,
        "session_file": session_file,
        "phone": phone,
        "phone_code_hash": sent.phone_code_hash,
        "status": "code_required",
        "url": None,
        "expires": None,
        "error": None,
        "result_phone": None,
        "created": time.time(),
        "task": None,
        "proxy_id": proxy_row["id"],
        "account_id": _acc_id,
    }
    PENDING[entry["id"]] = entry
    return _public(entry)


def _get(login_id: str) -> dict:
    entry = PENDING.get(login_id or "")
    if not entry:
        raise KeyError("Сессия входа не найдена или истекла. Начни вход заново.")
    return entry


async def get_status(login_id: str) -> dict:
    await _prune()
    return _public(_get(login_id))


async def submit_code(login_id: str, code: str) -> dict:
    await _prune()
    entry = _get(login_id)
    client = entry["client"]
    try:
        await client.sign_in(phone=entry["phone"], code=code.strip(), phone_code_hash=entry["phone_code_hash"])
    except SessionPasswordNeededError:
        entry["status"] = "password_required"
        entry["error"] = None
        return _public(entry)
    except PhoneCodeInvalidError:
        entry["error"] = "Неверный код. Попробуй ещё раз."
        return _public(entry)
    await _finish(entry)
    return _public(entry)


async def submit_password(login_id: str, password: str) -> dict:
    await _prune()
    entry = _get(login_id)
    try:
        await entry["client"].sign_in(password=password)
    except Exception as e:  # noqa: BLE001 - shown in the GUI, entry stays alive for retry
        entry["error"] = f"Неверный пароль двухфакторки: {e}"
        return _public(entry)
    if entry.get("task") and not entry["task"].done():
        entry["task"].cancel()
    await _finish(entry)
    return _public(entry)


async def relogin_account(account_id: int) -> dict:
    """Reset the local session of an existing account so the next login goes
    through its (ensured) proxy — backs the «Перезайти» IP-risk button."""
    from core import proxies as _proxies
    from core.paths import resolve_session_path

    acc = None
    try:
        async with legacy_db.aiosqlite.connect(legacy_db.DB_PATH) as c:
            c.row_factory = legacy_db.aiosqlite.Row
            cur = await c.execute(
                "SELECT id, phone, session_file FROM accounts WHERE id=?", (int(account_id),))
            acc = await cur.fetchone()
    except Exception:
        acc = None
    if not acc:
        return {"ok": False, "error": "Аккаунт не найден"}
    try:
        proxy_row = await _proxies.ensure_account_proxy(int(account_id))
    except _proxies.ProxyRequiredError as e:
        return {"ok": False, "error": str(e)}
    bases = []
    try:
        bases.append(resolve_session_path(acc["session_file"]))
    except Exception:
        pass
    if acc["session_file"]:
        bases.append(str(acc["session_file"]))
    for b in bases:
        for cand in (b, b + ".session", b + "-journal", b + ".session-journal"):
            try:
                Path(cand).unlink(missing_ok=True)
            except Exception:
                pass
    return {"ok": True,
            "reply": (f"♻ Сессия аккаунта {acc['phone']} сброшена. Войди заново (QR или код) во вкладке "
                      f"«📱 TG-аккаунты» — вход пойдёт через прокси {proxy_row['host']}:{proxy_row['port']}, "
                      "после входа красная метка IP-риска снимется.")}
