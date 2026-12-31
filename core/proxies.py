"""Per-account proxy pool (MTProto + SOCKS5).

Each Telegram account can be bound to its own proxy so every account
goes out through a different IP. Proxies can be added manually or
parsed from free-proxy listing sites (t.me/proxy & t.me/socks links,
socks5 URLs, plain host:port[:user:pass] lines).
"""
from __future__ import annotations

import asyncio
import re
import time
from urllib.parse import unquote

import aiosqlite

from config import DB_PATH

CREATE_SQL = """
CREATE TABLE IF NOT EXISTS proxies (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    protocol TEXT NOT NULL DEFAULT 'mtproto',
    host TEXT NOT NULL,
    port INTEGER NOT NULL,
    secret TEXT NOT NULL DEFAULT '',
    username TEXT NOT NULL DEFAULT '',
    password TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'unknown',
    latency_ms INTEGER,
    source TEXT NOT NULL DEFAULT '',
    account_id INTEGER,
    last_checked TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
"""


async def _ensure(db) -> None:
    await db.execute(CREATE_SQL)


def _row(r) -> dict:
    return {
        "id": int(r["id"]), "protocol": r["protocol"] or "mtproto",
        "host": r["host"], "port": int(r["port"]),
        "secret": r["secret"] or "", "username": r["username"] or "",
        "password": r["password"] or "", "status": r["status"] or "unknown",
        "latency_ms": r["latency_ms"], "source": r["source"] or "",
        "account_id": r["account_id"], "last_checked": r["last_checked"] or "",
        "created_at": r["created_at"] or "",
    }


async def list_proxies() -> list[dict]:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        await _ensure(db)
        cur = await db.execute("SELECT * FROM proxies ORDER BY id DESC")
        rows = [_row(r) for r in await cur.fetchall()]
        if rows:
            cur = await db.execute("SELECT id, phone FROM accounts")
            phones = {int(r["id"]): (r["phone"] or "") for r in await cur.fetchall()}
            for row in rows:
                aid = row.get("account_id")
                row["account_phone"] = phones.get(int(aid), "") if aid else ""
        return rows


async def add_proxy(data: dict) -> dict:
    proto = str(data.get("protocol") or "mtproto").strip().lower()
    if proto in ("mt", "mtproxy", "mtproto_proxy"):
        proto = "mtproto"
    elif proto not in ("mtproto", "socks5", "socks4"):
        proto = "socks5"
    host = str(data.get("host") or "").strip()
    try:
        port = int(data.get("port") or 0)
    except (TypeError, ValueError):
        port = 0
    secret = str(data.get("secret") or "").strip()
    username = str(data.get("username") or "").strip()
    password = str(data.get("password") or "").strip()
    source = str(data.get("source") or "manual")[:200]
    if not host or not (1 <= port <= 65535):
        return {"ok": False, "error": "Укажи хост и порт прокси (1–65535)"}
    if proto == "mtproto" and not secret:
        return {"ok": False, "error": "Для MTProto нужен секрет (secret из ссылки t.me/proxy)"}
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        await _ensure(db)
        cur = await db.execute(
            "SELECT id FROM proxies WHERE protocol=? AND host=? AND port=? AND secret=? AND username=?",
            (proto, host, port, secret, username),
        )
        old = await cur.fetchone()
        if old:
            return {"ok": True, "id": int(old["id"]), "exists": True,
                    "reply": "Такой прокси уже есть в базе"}
        cur = await db.execute(
            "INSERT INTO proxies (protocol, host, port, secret, username, password, source) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (proto, host, port, secret, username, password, source),
        )
        await db.commit()
        return {"ok": True, "id": int(cur.lastrowid), "exists": False,
                "reply": f"✅ Прокси {host}:{port} добавлен"}


async def delete_proxy(proxy_id: int) -> dict:
    async with aiosqlite.connect(DB_PATH) as db:
        await _ensure(db)
        await db.execute("DELETE FROM proxies WHERE id=?", (int(proxy_id),))
        await db.commit()
    return {"ok": True, "reply": "Прокси удалён"}


async def assign_proxy(proxy_id: int, account_id: int) -> dict:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        await _ensure(db)
        if account_id:
            cur = await db.execute("SELECT id, phone FROM accounts WHERE id=?", (int(account_id),))
            acc = await cur.fetchone()
            if not acc:
                return {"ok": False, "error": "Аккаунт не найден"}
            # one proxy per account: free the account's current proxy first,
            # and a proxy itself serves ONE account — take it from any previous holder
            await db.execute("UPDATE proxies SET account_id=NULL WHERE id=? AND account_id<>?",
                             (int(proxy_id), int(account_id)))
            await db.execute("UPDATE proxies SET account_id=NULL WHERE account_id=?", (int(account_id),))
            await db.execute("UPDATE proxies SET account_id=? WHERE id=?", (int(account_id), int(proxy_id)))
            await db.commit()
            return {"ok": True, "reply": f"🌐 Аккаунту {acc['phone']} назначен прокси #{proxy_id}"}
        await db.execute("UPDATE proxies SET account_id=NULL WHERE id=?", (int(proxy_id),))
        await db.commit()
        return {"ok": True, "reply": "Прокси снят с аккаунта"}


async def proxy_for_account(account_id: int) -> dict | None:
    if not account_id:
        return None
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        await _ensure(db)
        cur = await db.execute(
            "SELECT * FROM proxies WHERE account_id=? ORDER BY id DESC LIMIT 1",
            (int(account_id),),
        )
        r = await cur.fetchone()
        return _row(r) if r else None


# ---------------------------------------------------------------- parsing

_MTPROXY_RE = re.compile(
    r"(?:(?:https?://)?t\.me/|tg://)proxy\?(?:[^\"'\s<>]*&)?server=([^&\s\"'<>]+)&port=(\d{1,5})&secret=([^&\s\"'<>]+)")
_SOCKS_RE = re.compile(
    r"(?:(?:https?://)?t\.me/|tg://)socks\?(?:[^\"'\s<>]*&)?server=([^&\s\"'<>]+)&port=(\d{1,5})"
    r"(?:&user=([^&\s\"'<>]*))?(?:&pass=([^&\s\"'<>]*))?")
_SOCKS_URL_RE = re.compile(
    r"socks5?://(?:([^:@/\s\"'<>]+)(?::([^@/\s\"'<>]*))?@)?([A-Za-z0-9.-]+|\d{1,3}(?:\.\d{1,3}){3}):(\d{1,5})")
_LINE_RE = re.compile(
    r"(?m)^\s*(\d{1,3}(?:\.\d{1,3}){3}|[A-Za-z0-9-]+(?:\.[A-Za-z]{2,})+):(\d{1,5})"
    r"(?::([^\s:@/\"'<>]{1,80}))?(?::([^\s:@/\"'<>]{1,80}))?\s*$")


def parse_proxy_text(text: str, source: str = "") -> list[dict]:
    found: list[dict] = []
    seen: set[tuple] = set()

    def push(proto, host, port, secret="", username="", password=""):
        try:
            port = int(port)
        except (TypeError, ValueError):
            return
        host = unquote(str(host or "")).strip()
        if not host or not (1 <= port <= 65535):
            return
        key = (proto, host.lower(), port, secret, username)
        if key in seen:
            return
        seen.add(key)
        found.append({"protocol": proto, "host": host, "port": port,
                      "secret": unquote(secret or ""), "username": unquote(username or ""),
                      "password": unquote(password or ""), "source": source})

    for m in _MTPROXY_RE.finditer(text or ""):
        push("mtproto", m.group(1), m.group(2), m.group(3))
    for m in _SOCKS_RE.finditer(text or ""):
        push("socks5", m.group(1), m.group(2), "", m.group(3) or "", m.group(4) or "")
    for m in _SOCKS_URL_RE.finditer(text or ""):
        push("socks5", m.group(3), m.group(4), "", m.group(1) or "", m.group(2) or "")
    for m in _LINE_RE.finditer(text or ""):
        push("socks5", m.group(1), m.group(2), "", m.group(3) or "", m.group(4) or "")
    return found


async def import_from_site(url: str) -> dict:
    import httpx

    url = (url or "").strip()
    if not url:
        return {"ok": False, "error": "Впиши адрес сайта с прокси"}
    if "://" not in url:
        url = "https://" + url
    try:
        async with httpx.AsyncClient(timeout=20, follow_redirects=True,
                                     headers={"User-Agent": "Mozilla/5.0"}) as cl:
            r = await cl.get(url)
            r.raise_for_status()
            text = r.text
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"Не открылся сайт: {str(e)[:200]}"}
    parsed = parse_proxy_text(text, source=url)
    added = 0
    for item in parsed:
        res = await add_proxy(item)
        if res.get("ok") and not res.get("exists"):
            added += 1
    return {"ok": True, "found": len(parsed), "added": added,
            "reply": f"🌐 На сайте найдено прокси: {len(parsed)}, новых добавлено: {added}"}


# ---------------------------------------------------------------- checking

async def check_one(row: dict) -> tuple[bool, int | None]:
    t0 = time.time()
    try:
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(row["host"], int(row["port"])), timeout=5)
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:
            pass
        return True, int((time.time() - t0) * 1000)
    except Exception:
        return False, None


async def check_proxy(proxy_id: int) -> dict:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        await _ensure(db)
        cur = await db.execute("SELECT * FROM proxies WHERE id=?", (int(proxy_id),))
        r = await cur.fetchone()
        if not r:
            return {"ok": False, "error": "Прокси не найден"}
        row = _row(r)
    alive, ms = await check_one(row)
    status = "alive" if alive else "dead"
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "UPDATE proxies SET status=?, latency_ms=?, last_checked=datetime('now') WHERE id=?",
            (status, ms, int(proxy_id)),
        )
        await db.commit()
    return {"ok": True, "status": status, "latency_ms": ms,
            "reply": (f"✅ Прокси {row['host']}:{row['port']} живой ({ms} мс)" if alive
                      else f"❌ Прокси {row['host']}:{row['port']} не отвечает")}


async def check_all() -> dict:
    proxies = await list_proxies()
    alive = 0
    for row in proxies:
        res = await check_proxy(int(row["id"]))
        if res.get("status") == "alive":
            alive += 1
    return {"ok": True, "checked": len(proxies), "alive": alive,
            "reply": f"🔍 Проверено прокси: {len(proxies)}, живых: {alive}"}


# ---------------------------------------------------------------- telethon

def telethon_kwargs(row: dict | None) -> dict:
    """Kwargs for TelegramClient(...) from a proxy row ({} = direct)."""
    if not row:
        return {}
    proto = str(row.get("protocol") or "mtproto").lower()
    host = row["host"]
    port = int(row["port"])
    if proto.startswith("mt"):
        from telethon.network import ConnectionTcpMTProxyRandomizedIntermediate
        return {"connection": ConnectionTcpMTProxyRandomizedIntermediate,
                "proxy": (host, port, row.get("secret") or "")}
    user = row.get("username") or ""
    pw = row.get("password") or ""
    if user:
        return {"proxy": ("socks5", host, port, True, user, pw)}
    return {"proxy": ("socks5", host, port, True)}


async def client_kwargs_for_account(account_id: int) -> dict:
    return telethon_kwargs(await proxy_for_account(int(account_id or 0)))


async def client_kwargs_for_session(session_file: str) -> dict:
    if not session_file:
        return {}
    base = str(session_file).replace("\\", "/").rstrip("/").split("/")[-1]
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        try:
            cur = await db.execute(
                "SELECT id FROM accounts WHERE session_file=? OR session_file LIKE ? LIMIT 1",
                (session_file, "%" + base),
            )
            acc = await cur.fetchone()
        except Exception:
            return {}
    if not acc:
        return {}
    return await client_kwargs_for_account(int(acc["id"]))


def proxy_label(row: dict | None) -> str:
    if not row:
        return "без прокси"
    proto = "MTProto" if str(row.get("protocol") or "").startswith("mt") else "SOCKS5"
    return f"{proto} {row['host']}:{row['port']}"
