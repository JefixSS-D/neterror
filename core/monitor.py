"""Monitoring data for the exe "🛰 Мониторинг" tab.

Per Telegram account: who we wrote to (logs), who replied (incoming),
how far each person got in the handoff funnel — sent → replied →
interested → transitioned to the handler → lured/converted — plus a
manual override stage the owner can set per person. Also serves the
unified structured logs (warmup / sends / incoming) for the log panel.

Manual stages live in `conv_stages(account_id, user_id, stage)`;
stage "auto" (or no row) means "detect it from the messages".
"""
from __future__ import annotations

import asyncio
import logging

import aiosqlite

from config import DB_PATH

log = logging.getLogger("net_error_bot")

FUNNEL = ["sent", "replied", "interested", "transitioned", "converted"]
STAGE_LABELS = {
    "sent": "📨 Отправлено",
    "replied": "💬 Ответил",
    "interested": "👀 Интерес",
    "transitioned": "➡️ Перешёл к обработчику",
    "converted": "🎣 Заманил",
    "refused": "🚫 Отказ",
}
MANUAL_STAGES = set(FUNNEL) | {"refused", "auto"}

_INTEREST = ("сколько", "цена", "цену", "стоит", "почём", "почем", "купить", "куплю",
             "заказ", "заказать", "доставка", "куда писать", "как купить", "интерес",
             "хочу", "давай", "прайс", "скидк", "беру", "согласен")
_TRANSITION = ("написал", "напишу", "связался", "свяжусь", "пишу ему", "пишу ей", "написал уже")
_REFUSED = ("нет спасибо", "не интересно", "неинтересно", "отстань", "не надо", "это спам")


async def ensure_stage_table() -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS conv_stages (
                account_id INTEGER NOT NULL,
                user_id TEXT NOT NULL,
                stage TEXT NOT NULL,
                updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (account_id, user_id)
            )""")
        await db.commit()


def auto_stage(incoming_texts: list[str]) -> str:
    """Detect the funnel stage from what the person wrote."""
    if not incoming_texts:
        return "sent"
    texts = [str(t or "").lower() for t in incoming_texts]
    if any(any(k in t for k in _TRANSITION) for t in texts):
        return "transitioned"
    if any(any(k in t for k in _INTEREST) for t in texts):
        return "interested"
    if any(any(k in t for k in _REFUSED) for t in texts):
        return "refused"
    return "replied"


def _effective(manual: str | None, incoming_texts: list[str]) -> tuple[str, str]:
    auto = auto_stage(incoming_texts)
    if manual and manual != "auto":
        return manual, auto
    return auto, auto


async def _load_people(account_id: int | None) -> list[dict]:
    """Merge logs (outgoing per account) + incoming + manual stages."""
    await ensure_stage_table()
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        if account_id:
            cur = await db.execute(
                "SELECT account_id, user_id, message, status, created_at FROM logs "
                "WHERE account_id=? ORDER BY id", (int(account_id),))
        else:
            cur = await db.execute(
                "SELECT account_id, user_id, message, status, created_at FROM logs ORDER BY id")
        out_rows = [dict(r) for r in await cur.fetchall()]
        cur = await db.execute("SELECT user_id, username, message, created_at FROM incoming ORDER BY id")
        in_rows = [dict(r) for r in await cur.fetchall()]
        cur = await db.execute("SELECT account_id, user_id, stage FROM conv_stages")
        stages = {(int(r["account_id"]), str(r["user_id"])): r["stage"] for r in await cur.fetchall()}

    incoming_by_user: dict[str, dict] = {}
    for r in in_rows:
        slot = incoming_by_user.setdefault(str(r["user_id"]), {"texts": [], "username": None, "last_at": ""})
        slot["texts"].append(r["message"] or "")
        if r.get("username"):
            slot["username"] = r["username"]
        slot["last_at"] = max(slot["last_at"], r["created_at"] or "")

    people: dict[tuple[int, str], dict] = {}
    for r in out_rows:
        if not r["user_id"]:
            continue
        key = (int(r["account_id"] or 0), str(r["user_id"]))
        p = people.setdefault(key, {"out_texts": [], "last_out_at": "", "sent_ok": 0})
        p["out_texts"].append(r["message"] or "")
        p["last_out_at"] = max(p["last_out_at"], r["created_at"] or "")
        if r.get("status") == "ok":
            p["sent_ok"] += 1
    # people who wrote first (no outgoing log) — only in the all-accounts view
    if not account_id:
        for uid, slot in incoming_by_user.items():
            people.setdefault((0, uid), {"out_texts": [], "last_out_at": "", "sent_ok": 0})

    result = []
    for (acc_id, uid), p in people.items():
        inc = incoming_by_user.get(uid, {"texts": [], "username": None, "last_at": ""})
        manual = stages.get((acc_id, uid))
        eff, auto = _effective(manual, inc["texts"])
        result.append({
            "account_id": acc_id,
            "user_id": uid,
            "username": inc.get("username") or uid,
            "stage": eff,
            "auto_stage": auto,
            "manual_stage": manual or "auto",
            "stage_label": STAGE_LABELS.get(eff, eff),
            "sent_count": p["sent_ok"],
            "incoming_count": len(inc["texts"]),
            "last_outgoing": p["out_texts"][-1] if p["out_texts"] else "",
            "last_incoming": inc["texts"][-1] if inc["texts"] else "",
            "last_at": max(p["last_out_at"], inc["last_at"] or ""),
        })
    result.sort(key=lambda x: x["last_at"] or "", reverse=True)
    return result


async def list_accounts_stats() -> dict:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute("SELECT * FROM accounts ORDER BY id")
        accounts = [dict(r) for r in await cur.fetchall()]
        try:
            cur = await db.execute("SELECT * FROM warmup")
            warm = {int(r["account_id"]): dict(r) for r in await cur.fetchall()}
        except Exception:
            warm = {}
        try:
            cur = await db.execute("SELECT * FROM proxies WHERE account_id IS NOT NULL")
            proxy_by_acc = {
                int(r["account_id"]): {"id": int(r["id"]), "protocol": r["protocol"] or "mtproto",
                                       "host": r["host"], "port": int(r["port"]),
                                       "status": r["status"] or "unknown"}
                for r in await cur.fetchall()
            }
        except Exception:
            proxy_by_acc = {}
    people = await _load_people(None)
    by_acc: dict[int, list[dict]] = {}
    for p in people:
        by_acc.setdefault(p["account_id"], []).append(p)
    out = []
    for a in accounts:
        stats = {"persons": 0, "sent": 0, "replied": 0, "interested": 0,
                 "transitioned": 0, "converted": 0, "refused": 0}
        for p in by_acc.get(int(a["id"]), []):
            stats["persons"] += 1
            st = p["stage"]
            if st in stats:
                stats[st] += 1
            elif p["sent_count"]:
                stats["sent"] += 1
        w = warm.get(int(a["id"]), {})
        out.append({
            "id": int(a["id"]),
            "phone": a.get("phone") or "",
            "status": a.get("status") or "",
            "spam_status": a.get("spam_status") or "unknown",
            "spam_block_until": a.get("spam_block_until") or "",
            "sent_today": int(a.get("sent_today") or 0),
            "warmup_day": int(w.get("day") or 1),
            "warmup_status": w.get("status") or "cold",
            "warmup_actions_today": int(w.get("actions_today") or 0),
            "proxy": proxy_by_acc.get(int(a["id"])),
            "stats": stats,
        })
    return {"ok": True, "accounts": out}


async def list_conversations(account_id: int | None = None) -> dict:
    people = await _load_people(account_id or None)
    return {"ok": True, "account_id": account_id or 0, "people": people}


async def get_thread(account_id: int, user_id: str) -> dict:
    await ensure_stage_table()
    uid = str(user_id or "").strip()
    if not uid:
        return {"ok": False, "error": "Не указан человек (user_id)"}
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        msgs: list[dict] = []
        if account_id:
            cur = await db.execute(
                "SELECT message, status, created_at FROM logs WHERE account_id=? AND user_id=? ORDER BY id",
                (int(account_id), uid))
            for r in await cur.fetchall():
                msgs.append({"dir": "out", "text": r["message"] or "", "time": r["created_at"] or "",
                             "status": r["status"] or ""})
        cur = await db.execute(
            "SELECT username, message, status, created_at FROM incoming WHERE user_id=? ORDER BY id", (uid,))
        username = uid
        in_texts: list[str] = []
        for r in await cur.fetchall():
            if r["username"]:
                username = r["username"]
            in_texts.append(r["message"] or "")
            msgs.append({"dir": "in", "text": r["message"] or "", "time": r["created_at"] or "",
                         "status": r["status"] or ""})
        cur = await db.execute("SELECT stage FROM conv_stages WHERE account_id=? AND user_id=?",
                               (int(account_id or 0), uid))
        row = await cur.fetchone()
        manual = row["stage"] if row else "auto"
    msgs.sort(key=lambda m: m["time"] or "")
    eff, auto = _effective(manual, in_texts)
    return {"ok": True, "account_id": int(account_id or 0), "user_id": uid, "username": username,
            "stage": eff, "auto_stage": auto, "manual_stage": manual,
            "stage_label": STAGE_LABELS.get(eff, eff), "messages": msgs}


async def set_stage(account_id: int, user_id: str, stage: str) -> dict:
    await ensure_stage_table()
    stage = str(stage or "auto").strip()
    if stage not in MANUAL_STAGES:
        return {"ok": False, "error": f"Неизвестный статус: {stage}"}
    uid = str(user_id or "").strip()
    if not uid:
        return {"ok": False, "error": "Не указан человек (user_id)"}
    async with aiosqlite.connect(DB_PATH) as db:
        if stage == "auto":
            await db.execute("DELETE FROM conv_stages WHERE account_id=? AND user_id=?",
                             (int(account_id or 0), uid))
        else:
            await db.execute("""
                INSERT INTO conv_stages (account_id, user_id, stage) VALUES (?, ?, ?)
                ON CONFLICT(account_id, user_id) DO UPDATE SET stage=excluded.stage,
                    updated_at=CURRENT_TIMESTAMP""", (int(account_id or 0), uid, stage))
        await db.commit()
    return {"ok": True, "account_id": int(account_id or 0), "user_id": uid, "stage": stage,
            "reply": f"✅ Статус человека ({uid}): {STAGE_LABELS.get(stage, stage)}"}


async def unified_logs(kind: str = "all", account_id: int | None = None, limit: int = 80) -> dict:
    kind = str(kind or "all")
    if kind not in ("all", "warmup", "send", "incoming"):
        return {"ok": False, "error": "Неизвестный вид логов"}
    limit = max(1, min(int(limit or 80), 300))
    rows: list[dict] = []
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        phones: dict[int, str] = {}
        try:
            cur = await db.execute("SELECT id, phone FROM accounts")
            phones = {int(r["id"]): r["phone"] or "" for r in await cur.fetchall()}
        except Exception:
            pass
        if kind in ("all", "warmup"):
            q = ("SELECT wl.account_id, wl.action, wl.target, wl.status, wl.error, wl.created_at "
                 "FROM warmup_logs wl")
            params: tuple = ()
            if account_id:
                q += " WHERE wl.account_id=?"
                params = (int(account_id),)
            q += " ORDER BY wl.id DESC LIMIT ?"
            cur = await db.execute(q, params + (limit,))
            for r in await cur.fetchall():
                rows.append({"kind": "warmup", "time": r["created_at"] or "",
                             "account_id": int(r["account_id"] or 0),
                             "phone": phones.get(int(r["account_id"] or 0), ""),
                             "target": r["target"] or "", "text": r["action"] or "",
                             "status": r["status"] or "", "error": r["error"] or ""})
        if kind in ("all", "send"):
            q = "SELECT account_id, user_id, message, status, error, created_at FROM logs"
            params = ()
            if account_id:
                q += " WHERE account_id=?"
                params = (int(account_id),)
            q += " ORDER BY id DESC LIMIT ?"
            cur = await db.execute(q, params + (limit,))
            for r in await cur.fetchall():
                rows.append({"kind": "send", "time": r["created_at"] or "",
                             "account_id": int(r["account_id"] or 0),
                             "phone": phones.get(int(r["account_id"] or 0), ""),
                             "target": str(r["user_id"] or ""), "text": r["message"] or "",
                             "status": r["status"] or "", "error": r["error"] or ""})
        if kind in ("all", "incoming"):
            cur = await db.execute(
                "SELECT user_id, username, message, status, created_at FROM incoming ORDER BY id DESC LIMIT ?",
                (limit,))
            for r in await cur.fetchall():
                cur2 = await db.execute(
                    "SELECT account_id FROM logs WHERE user_id=? ORDER BY id DESC LIMIT 1", (str(r["user_id"]),))
                mrow = await cur2.fetchone()
                acc = int(mrow["account_id"]) if mrow else 0
                if account_id and acc != int(account_id):
                    continue
                rows.append({"kind": "incoming", "time": r["created_at"] or "",
                             "account_id": acc, "phone": phones.get(acc, ""),
                             "target": r["username"] or str(r["user_id"] or ""),
                             "text": r["message"] or "", "status": r["status"] or "", "error": ""})
    rows.sort(key=lambda x: x["time"] or "", reverse=True)
    return {"ok": True, "kind": kind, "account_id": account_id or 0, "logs": rows[:limit]}


# ---------------------------------------------------------------- live chats (Telethon)

async def _open_account(account_id: int):
    """Connected + authorized TelegramClient for an account (proxy-aware)."""
    import database as legacy_db
    from telethon import TelegramClient

    from core import proxies as prox
    from core.paths import resolve_session_path

    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute("SELECT * FROM accounts WHERE id=?", (int(account_id),))
        acc = await cur.fetchone()
    if not acc:
        raise ValueError("Аккаунт не найден")
    cfg = await legacy_db.get_all_settings()
    try:
        api_id = int(cfg.get("api_id") or 0)
    except (TypeError, ValueError):
        api_id = 0
    api_hash = cfg.get("api_hash") or ""
    if not api_id or not api_hash:
        raise ValueError("Не настроены api_id/api_hash (⚙️ Настройки → Telegram)")
    try:
        _kw = await prox.client_kwargs_for_account(int(acc["id"]))
    except prox.ProxyRequiredError as e:
        raise ValueError(str(e))
    client = TelegramClient(resolve_session_path(acc["session_file"]), api_id, api_hash, **_kw)
    await asyncio.wait_for(client.connect(), timeout=30)
    if not await client.is_user_authorized():
        try:
            await client.disconnect()
        except Exception:
            pass
        raise ValueError("Сессия аккаунта не авторизована (разлогинена)")
    return client


def _iso(dt) -> str:
    try:
        return dt.strftime("%Y-%m-%d %H:%M:%S") if dt else ""
    except Exception:
        return str(dt or "")


async def _resolve_entity(client, peer_id: int):
    try:
        return await client.get_entity(int(peer_id))
    except Exception:
        pass
    # Channels/groups often need a dialogs scan to learn the access hash.
    async for d in client.iter_dialogs(limit=200):
        if int(d.id) == int(peer_id):
            return d.entity
    raise ValueError("Чат не найден в диалогах аккаунта")


async def list_dialogs(account_id: int, limit: int = 80) -> dict:
    try:
        client = await _open_account(account_id)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e)[:300]}
    try:
        out = []
        async for d in client.iter_dialogs(limit=int(limit)):
            ent = d.entity
            if getattr(ent, "broadcast", False):
                kind = "channel"
            elif d.is_group:
                kind = "group"
            elif getattr(ent, "bot", False):
                kind = "bot"
            else:
                kind = "user"
            msg = d.message
            out.append({
                "peer_id": int(d.id), "name": d.name or "",
                "username": getattr(ent, "username", "") or "",
                "kind": kind, "unread": int(d.unread_count or 0),
                "last_text": ((msg.message if msg else "") or "")[:140],
                "last_time": _iso(getattr(msg, "date", None)) if msg else "",
            })
        return {"ok": True, "account_id": int(account_id), "dialogs": out}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e)[:300]}
    finally:
        try:
            await client.disconnect()
        except Exception:
            pass


async def get_chat_messages(account_id: int, peer_id: int, limit: int = 60) -> dict:
    try:
        client = await _open_account(account_id)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e)[:300]}
    try:
        entity = await _resolve_entity(client, peer_id)
        msgs = await client.get_messages(entity, limit=int(limit))
        out = []
        for m in reversed(msgs):
            text = m.message or ""
            if not text and getattr(m, "media", None):
                text = "🖼 Медиа"
            out.append({"id": int(m.id), "out": bool(m.out), "text": text,
                        "time": _iso(m.date), "edited": _iso(getattr(m, "edit_date", None))})
        return {"ok": True, "account_id": int(account_id), "peer_id": int(peer_id), "messages": out}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e)[:300]}
    finally:
        try:
            await client.disconnect()
        except Exception:
            pass


async def _chat_action(account_id: int, peer_id: int, fn) -> dict:
    try:
        client = await _open_account(account_id)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e)[:300]}
    try:
        entity = await _resolve_entity(client, peer_id)
        return await fn(client, entity)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e)[:300]}
    finally:
        try:
            await client.disconnect()
        except Exception:
            pass


async def send_chat_message(account_id: int, peer_id: int, text: str) -> dict:
    async def do(client, entity):
        sent = await client.send_message(entity, text)
        return {"ok": True, "id": int(sent.id), "reply": "✅ Сообщение отправлено"}
    return await _chat_action(account_id, peer_id, do)


async def edit_chat_message(account_id: int, peer_id: int, message_id: int, text: str) -> dict:
    async def do(client, entity):
        await client.edit_message(entity, int(message_id), text)
        return {"ok": True, "reply": "✅ Сообщение изменено"}
    return await _chat_action(account_id, peer_id, do)


async def delete_chat_messages(account_id: int, peer_id: int, message_ids: list) -> dict:
    async def do(client, entity):
        ids = [int(x) for x in (message_ids or [])]
        if not ids:
            return {"ok": False, "error": "Не выбрано сообщений для удаления"}
        await client.delete_messages(entity, ids)
        return {"ok": True, "reply": f"🗑 Удалено сообщений: {len(ids)}"}
    return await _chat_action(account_id, peer_id, do)
