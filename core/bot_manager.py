"""Founder-only Telegram bot management + auto-recreation via @BotFather.

If the current bot is blocked/revoked, the server uses an authorized Telegram
*user account* added in the panel (sessions/*.session) to ask @BotFather for a
new bot with /newbot and switches the control bot to the new token.
"""
from __future__ import annotations

import asyncio
import os
import re
import secrets
import threading
import time
from pathlib import Path

import httpx
from telethon import TelegramClient

import database as db
from core import store

TOKEN_RE = re.compile(r"\b\d{6,}:[A-Za-z0-9_-]{30,}\b")
_watchdog_started = False
_bot_instance = None


async def bot_status() -> dict:
    token = await store.get_setting("bot_token")
    row = await bot_health(token) if token else {"ok": False, "error": "Токен не задан"}
    return {
        "configured": bool(token),
        "token_masked": (token[:8] + "…" + token[-4:]) if token else "",
        "username": await store.get_setting("bot_username", ""),
        "auto_replace": (await store.get_setting("bot_auto_replace", "1")) == "1",
        "health": row,
        "last_error": await store.get_setting("bot_last_error", ""),
    }


async def bot_health(token: str) -> dict:
    if not token:
        return {"ok": False, "error": "нет токена"}
    try:
        async with httpx.AsyncClient(timeout=10.0) as c:
            r = await c.get(f"https://api.telegram.org/bot{token}/getMe")
            d = r.json()
            if d.get("ok"):
                return {"ok": True, "username": "@" + d["result"].get("username", ""),
                        "name": d["result"].get("first_name", "")}
            return {"ok": False, "error": f"{d.get('error_code')} {d.get('description')}"}
    except Exception as e:
        return {"ok": False, "error": str(e)[:150]}


def _resolve_session_path(raw: str) -> str:
    """Accounts store absolute paths in the exe; legacy rows may hold a bare
    name or 'sessions/<name>'. Resolve against the real SESSIONS_DIR."""
    from core.paths import SESSIONS_DIR

    path = str(raw or "").strip()
    if os.path.isabs(path):
        return path
    name = path[len("sessions/"):] if path.startswith("sessions/") else path
    return str(Path(SESSIONS_DIR) / name)


async def create_bot_via_botfather(display_name: str = "", username: str = "") -> dict:
    """Drive @BotFather /newbot using an active user session from the panel.

    NEVER raises: every failure path returns {"ok": False, "error": ...} so
    the GUI shows a readable reason instead of a bare HTTP 500
    ('Internal Server Error' toast).
    """
    client = None
    try:
        acc = await db.get_active_account()
        if not acc:
            return {"ok": False, "error": "Нет активного Telegram-аккаунта для связи с @BotFather"}
        from core.tg_accounts import _cfg

        try:
            api_id, api_hash = await _cfg()
        except Exception as e:  # missing/invalid api_id/api_hash in settings
            return {"ok": False, "error": str(e)[:300]}
        session_path = _resolve_session_path(acc[2])

        name = (display_name or "net_error_bot Control").strip()[:60]
        base = re.sub(r"[^a-zA-Z0-9_]", "", (username or "net_error_control")).lower()
        if len(base) < 5:
            base = "net_error_control"
        if not base.endswith("bot"):
            base += "_bot"
        candidates = [base] + [f"{base[:24]}{secrets.token_hex(2)}_bot" for _ in range(5)]

        from core import proxies as _proxies
        client = TelegramClient(session_path, api_id, api_hash, **await _proxies.client_kwargs_for_account(acc[0]))
        # connect() + explicit authorization check — NEVER client.start():
        # on a server it would block on an interactive phone/code prompt.
        await asyncio.wait_for(client.connect(), timeout=30)
        if not await client.is_user_authorized():
            return {"ok": False, "error": "Сессия аккаунта не авторизована (Telegram мог отозвать вход). Зайди в аккаунт заново по QR во вкладке «📱 TG-аккаунты»."}

        token = ""
        used_username = ""
        try:
            for candidate in candidates:
                async with client.conversation("@BotFather", timeout=45) as conv:
                    await conv.send_message("/newbot")
                    await conv.get_response()  # instructions: choose a name
                    await conv.send_message(name)
                    step = await conv.get_response()
                    if "username" not in (step.text or "").lower():
                        return {"ok": False, "error": "BotFather не запросил username: " + (step.text or "")[:150]}
                    await conv.send_message(candidate)
                    final = await conv.get_response()
                    text = final.text or ""
                    m = TOKEN_RE.search(text)
                    if m:
                        token = m.group(0)
                        used_username = candidate
                        break
                    if "taken" in text.lower() or "занят" in text.lower():
                        await asyncio.sleep(1)
                        continue
                    return {"ok": False, "error": "BotFather: " + text[:200]}
        except Exception as e:
            return {"ok": False, "error": f"Ошибка связи с @BotFather: {str(e)[:200]}"}

        if not token:
            return {"ok": False, "error": "Не удалось получить токен (все имена заняты или лимит)"}
        health = await bot_health(token)
        if not health["ok"]:
            return {"ok": False, "error": f"Получен нерабочий токен: {health['error']}"}

        await store.set_setting("bot_token", token)
        await store.set_setting("bot_username", used_username)
        await store.set_setting("bot_last_error", "")
        await store.audit(None, "botfather_create", f"Создан @{used_username} через аккаунт #{acc[0]}")
        restart_bot(token)  # sync function — do NOT await (that 500'd on success!)
        return {"ok": True, "username": f"@{used_username}", "reply": f"✅ Создан новый бот @{used_username}, токен сохранён на сервере"}
    except Exception as e:
        try:
            await store.set_setting("bot_last_error", str(e)[:300])
        except Exception:
            pass
        return {"ok": False, "error": f"Не удалось создать бота через BotFather: {e}"[:300]}
    finally:
        if client is not None:
            try:
                await client.disconnect()
            except Exception:
                pass

async def ensure_bot_alive() -> dict:
    """Health-check bot; recreate via BotFather when blocked/revoked."""
    auto = (await store.get_setting("bot_auto_replace", "1")) == "1"
    token = await store.get_setting("bot_token")
    if not token:
        return {"ok": False, "error": "бот не настроен"}
    health = await bot_health(token)
    if health["ok"]:
        return {"ok": True, "status": "alive", "username": health["username"]}
    await store.set_setting("bot_last_error", health["error"])
    await store.audit(None, "bot_unhealthy", health["error"])
    if auto:
        res = await create_bot_via_botfather()
        if res["ok"]:
            return {"ok": True, "status": "recreated", **res}
        return {"ok": False, "status": "recreate_failed", "error": res["error"]}
    return {"ok": False, "status": "blocked", "error": health["error"]}


def restart_bot(token: str):
    global _bot_instance
    from core.telegram_bot import TGBot
    if _bot_instance is not None:
        try:
            _bot_instance.stop()
        except Exception:
            pass
    bot = TGBot(token)
    _bot_instance = bot
    threading.Thread(target=lambda: asyncio.run(bot.loop()), daemon=True, name="neterror-tgbot").start()


def start_watchdog():
    global _watchdog_started
    if _watchdog_started:
        return
    _watchdog_started = True

    def loop():
        while True:
            time.sleep(60)
            try:
                token = asyncio.run(store.get_setting("bot_token"))
                if token:
                    res = asyncio.run(ensure_bot_alive())
                    if not res.get("ok"):
                        print("[bot_manager]", res.get("error"))
            except Exception as e:
                print("[bot_manager] watchdog:", e)

    threading.Thread(target=loop, daemon=True, name="neterror-bot-watchdog").start()
