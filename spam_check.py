"""Real spam-limit check through @SpamBot — answers in seconds.

Flow: connect with the account's saved session (connect() +
is_user_authorized() — NEVER client.start(), which blocks on an
interactive prompt on a server), send /start to @SpamBot and read the
bot's reply through a conversation (so we never parse our own outgoing
"/start" like the old sleep(4)+get_messages version did). If the first
reply is just a menu, click the 'Is my account limited?' inline button
when present and poll the dialog for the verdict message.

Returns {"ok": bool, "status": ..., "reply"/"error": ...} and writes the
result into accounts.spam_status. Never raises.
"""
import asyncio
import re

from telethon import TelegramClient

import database as db
from core.paths import resolve_session_path

SPAMBOT = "SpamBot"

# Order matters: "нет ограничений" contains the substring "ограничен",
# so CLEAN must be checked before LIMITED.
_CLEAN = (
    "no limits", "good news", "free as a bird", "free from", "free of",
    "not limited", "no restrictions", "without restrictions", "without limits",
    "нет ограничений", "не ограничен", "ограничений нет", "без ограничений",
    "не наложено", "не имеет ограничений", "свободен",
)
_BANNED = (
    "permanently banned", "permanent ban", "permanently limited", "permanent",
    "навсегда заблокирован", "заблокирован навсегда", "постоянная блокировка",
    "постоянный блок", "навсегда ограничен",
)
# Strong limit phrases are checked BEFORE the clean list: a real block
# message must not be masked by incidental "free"-like words.
_LIMITED_STRONG = (
    "temporarily limited", "currently limited", "you are limited", "you're limited",
    "limited until", "restricted until", "currently restricted", "is restricted",
    "временно ограничен", "ограничен до", "ограничен на срок",
    "наложено ограничение", "наложены ограничения",
)
# Broad fallback, only after clean phrases had their chance (note: the
# clean Russian verdict "свободен от каких-либо ограничений" contains the
# substring "ограничен" — checking this first was the original bug).
_LIMITED = (
    "limited", "restricted", "ограничен", "ограничения действуют",
    "к сожалению", "unfortunately",
)

_MONTHS = {
    "янв": 1, "фев": 2, "мар": 3, "апр": 4, "мая": 5, "май": 5, "июн": 6,
    "июл": 7, "авг": 8, "сен": 9, "окт": 10, "ноя": 11, "дек": 12,
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}


def _extract_until(text: str):
    """Best-effort 'limited until' date -> 'YYYY-MM-DD' or None."""
    m = re.search(r"(\d{4})-(\d{2})-(\d{2})", text)
    if m:
        return m.group(0)
    m = re.search(r"(\d{1,2})[./](\d{1,2})[./](\d{4})", text)
    if m:
        d, mo, y = (int(x) for x in m.groups())
        return f"{y:04d}-{mo:02d}-{d:02d}"
    m = re.search(r"(\d{1,2})\s+([A-Za-zА-Яа-я]{3,9})\s+(\d{4})", text)
    if m:
        day, mon_str, year = m.groups()
        month = _MONTHS.get(mon_str.lower()[:3])
        if month:
            return f"{int(year):04d}-{month:02d}-{int(day):02d}"
    return None


def parse_spam_reply(text: str):
    """-> (status, block_until) with status clean|limited|banned|unknown.

    Order: banned → strong limit phrases → clean/freedom phrases → broad
    limit hints. (The old clean-first order with a too-narrow clean list
    misread «свободен от каких-либо ограничений» as a block.)"""
    t = (text or "").lower()
    if any(k in t for k in _BANNED):
        return "banned", None
    if any(k in t for k in _LIMITED_STRONG):
        return "limited", _extract_until(text or "")
    if any(k in t for k in _CLEAN):
        return "clean", None
    if any(k in t for k in _LIMITED):
        return "limited", _extract_until(text or "")
    return "unknown", None


def _flatten_buttons(resp):
    flat = []
    for b in getattr(resp, "buttons", None) or []:
        if isinstance(b, (list, tuple)):
            flat.extend(b)
        else:
            flat.append(b)
    return flat


def _find_limit_button_index(resp):
    """Flat index of the 'Is my account limited?' inline button, if any."""
    for i, b in enumerate(_flatten_buttons(resp)):
        txt = (getattr(b, "text", "") or "").lower()
        if "limit" in txt or "огранич" in txt:
            return i
    return None


async def _wait_for_verdict(client, after_id: int, timeout: float = 20.0):
    """Poll the @SpamBot dialog for a NEW bot message with a clear verdict."""
    loop = asyncio.get_event_loop()
    deadline = loop.time() + timeout
    best = ""
    while loop.time() < deadline:
        try:
            msgs = await client.get_messages(SPAMBOT, limit=5)
        except Exception:
            msgs = []
        for m in msgs or []:
            if int(getattr(m, "id", 0) or 0) <= after_id or getattr(m, "out", False):
                continue
            text = m.text or ""
            status, until = parse_spam_reply(text)
            if status != "unknown":
                return status, until, text
            if text:
                best = text
        await asyncio.sleep(1.5)
    return "unknown", None, best


async def check_spam(account_id):
    """Check one account via @SpamBot. Returns a result dict; never raises."""
    client = None
    try:
        async with db.aiosqlite.connect(db.DB_PATH) as conn:
            conn.row_factory = db.aiosqlite.Row
            cur = await conn.execute("SELECT * FROM accounts WHERE id=?", (account_id,))
            acc = await cur.fetchone()
        if not acc:
            return {"ok": False, "error": f"Аккаунт #{account_id} не найден"}

        from core.tg_accounts import _cfg

        try:
            api_id, api_hash = await _cfg()
        except Exception as e:  # api_id/api_hash missing or placeholder
            return {"ok": False, "error": str(e)[:300]}

        session_path = resolve_session_path(acc["session_file"])
        from core import proxies as _proxies
        try:
            _kw = await _proxies.client_kwargs_for_account(account_id)
        except _proxies.ProxyRequiredError as e:
            return {"ok": False, "error": str(e)[:300]}
        client = TelegramClient(session_path, api_id, api_hash, **_kw)
        await asyncio.wait_for(client.connect(), timeout=30)
        if not await client.is_user_authorized():
            await db.set_spam_status(account_id, "error")
            return {"ok": False, "status": "error",
                    "error": "Сессия аккаунта не авторизована (Telegram мог отозвать вход). "
                             "Зайди заново по QR во вкладке «📱 TG-аккаунты»."}

        text = ""
        status, until = "unknown", None
        async with client.conversation(SPAMBOT, timeout=25) as conv:
            sent = await conv.send_message("/start")
            after_id = int(getattr(sent, "id", 0) or 0)
            try:
                resp = await conv.get_response()
            except asyncio.TimeoutError:
                resp = None
            if resp is not None:
                after_id = max(after_id, int(getattr(resp, "id", 0) or 0))
                text = resp.text or ""
                status, until = parse_spam_reply(text)
            if status == "unknown":
                clicked = False
                if resp is not None:
                    idx = _find_limit_button_index(resp)
                    if idx is not None:
                        try:
                            await resp.click(idx)
                            clicked = True
                        except Exception:
                            clicked = False
                if not clicked:
                    await conv.send_message("Is my account limited?")
                status, until, verdict_text = await _wait_for_verdict(client, after_id, timeout=20)
                if verdict_text:
                    text = verdict_text

        if status == "clean":
            await db.set_spam_status(account_id, "clean")
            reply = "✅ Спамблока нет — аккаунт чистый (@SpamBot)"
        elif status == "limited":
            await db.set_spam_status(account_id, "limited", until)
            reply = f"⛔ Аккаунт ограничен до {until}" if until else "⛔ Аккаунт ограничен (спамблок)"
        elif status == "banned":
            await db.set_spam_status(account_id, "banned")
            reply = "⛔ Постоянная блокировка аккаунта"
        else:
            await db.set_spam_status(account_id, "unknown")
            reply = "❓ @SpamBot ответил, но вердикт не распознан: " + (text or "")[:200]
        return {"ok": True, "status": status, "reply": reply, "bot_text": (text or "")[:500]}

    except asyncio.TimeoutError:
        try:
            await db.set_spam_status(account_id, "error")
        except Exception:
            pass
        return {"ok": False, "status": "error",
                "error": "@SpamBot не ответил вовремя — проверь интернет и попробуй ещё раз"}
    except Exception as e:  # includes FloodWaitError with seconds in message
        try:
            await db.set_spam_status(account_id, "error")
        except Exception:
            pass
        return {"ok": False, "status": "error", "error": f"Ошибка проверки спама: {e}"[:300]}
    finally:
        if client is not None:
            try:
                await client.disconnect()
            except Exception:
                pass


async def check_all_spam():
    """Check every active account sequentially; returns list of result dicts."""
    results = []
    async with db.aiosqlite.connect(db.DB_PATH) as conn:
        cur = await conn.execute("SELECT id FROM accounts WHERE status='active'")
        accounts = await cur.fetchall()
    for (acc_id,) in accounts:
        res = await check_spam(acc_id)
        results.append(res)
        print(f"[spam] аккаунт {acc_id}: {res.get('reply') or res.get('error')}")
        await asyncio.sleep(3)
    return results
