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
    country TEXT NOT NULL DEFAULT '',
    account_id INTEGER,
    last_checked TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
"""


async def _ensure(db) -> None:
    await db.execute(CREATE_SQL)
    cur = await db.execute("PRAGMA table_info(proxies)")
    cols = {r[1] for r in await cur.fetchall()}
    if "country" not in cols:
        await db.execute("ALTER TABLE proxies ADD COLUMN country TEXT NOT NULL DEFAULT ''")
        await db.commit()


def _row(r) -> dict:
    return {
        "id": int(r["id"]), "protocol": r["protocol"] or "mtproto",
        "host": r["host"], "port": int(r["port"]),
        "secret": r["secret"] or "", "username": r["username"] or "",
        "password": r["password"] or "", "status": r["status"] or "unknown",
        "latency_ms": r["latency_ms"], "source": r["source"] or "",
        "country": (r["country"] or "") if "country" in r.keys() else "",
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
    country = str(data.get("country") or "")[:8].upper()
    _lat = data.get("ping_ms") or data.get("latency_ms")
    try:
        latency = int(_lat) if _lat else None
    except (TypeError, ValueError):
        latency = None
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
            if country or latency:
                await db.execute(
                    "UPDATE proxies SET country=COALESCE(NULLIF(?, ''), country),"
                    " latency_ms=COALESCE(?, latency_ms) WHERE id=?",
                    (country, latency, int(old["id"])),
                )
                await db.commit()
            return {"ok": True, "id": int(old["id"]), "exists": True,
                    "reply": "Такой прокси уже есть в базе"}
        cur = await db.execute(
            "INSERT INTO proxies (protocol, host, port, secret, username, password, source, country, latency_ms) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (proto, host, port, secret, username, password, source, country, latency),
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


# ---------------------------------------------------------------- strict gate
# POLICY: no direct connections, ever. Every TelegramClient must be created
# through telethon_kwargs(await ensure_account_proxy(...)) — if no working
# proxy exists we raise ProxyRequiredError BEFORE any socket is opened.

class ProxyRequiredError(RuntimeError):
    """Raised when an account has no working proxy (direct connect forbidden)."""


def is_fake_tls_ee(secret) -> bool:
    """ee-secrets = FakeTLS: Telethon 1.46 silently drops the SNI domain
    ('until domain support is added'), so ee proxies are never auto-picked."""
    return str(secret or "").strip().lower().startswith("ee")


async def _save_check(proxy_id: int, status: str, ms) -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "UPDATE proxies SET status=?, latency_ms=?, last_checked=datetime('now') WHERE id=?",
            (status, ms, int(proxy_id)),
        )
        await db.commit()


async def set_direct_ip_risk(account_id: int, value: bool) -> None:
    """Remember that this account's session entered Telegram without a proxy
    (i.e. from the home IP) until it logs in fresh through a proxy."""
    try:
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute("UPDATE accounts SET direct_ip_risk=? WHERE id=?",
                             (1 if value else 0, int(account_id)))
            await db.commit()
    except Exception:
        pass


async def pick_free_proxy() -> dict | None:
    """Best free (unassigned) working proxy: non-ee first, then lowest measured
    latency. Candidates are TCP-checked in parallel (max 12)."""
    proxies = await list_proxies()
    usable = [p for p in proxies if not p.get("account_id") and not is_fake_tls_ee(p.get("secret"))]
    if not usable:
        return None
    usable.sort(key=lambda p: (p.get("latency_ms") is None, p.get("latency_ms") or 10 ** 9, int(p["id"])))
    candidates = usable[:12]
    results = await asyncio.gather(*[check_one(p) for p in candidates])
    best = None
    for row, (alive, ms) in zip(candidates, results):
        await _save_check(int(row["id"]), "alive" if alive else "dead", ms)
        if alive and (best is None or (ms or 0) < (best[1] or 0)):
            best = (row, ms)
    if best:
        row = dict(best[0])
        row["status"] = "alive"
        row["latency_ms"] = best[1]
        return row
    return None


async def ensure_account_proxy(account_id: int, auto_assign: bool = True) -> dict:
    """Return a VERIFIED working proxy pinned to the account, or raise
    ProxyRequiredError. A dead pinned proxy is freed and replaced; with no
    replacement available we raise — never a direct-connection fallback."""
    acc_id = int(account_id or 0)
    cur = await proxy_for_account(acc_id)
    if cur:
        alive, ms = await check_one(cur)
        if alive:
            if cur.get("status") != "alive" or cur.get("latency_ms") != ms:
                await _save_check(int(cur["id"]), "alive", ms)
                cur = dict(cur)
                cur["status"] = "alive"
                cur["latency_ms"] = ms
            return cur
        await _save_check(int(cur["id"]), "dead", ms)
        await assign_proxy(0, acc_id)  # free the dead one
    if auto_assign:
        repl = await pick_free_proxy()
        if repl:
            await assign_proxy(int(repl["id"]), acc_id)
            pinned = await proxy_for_account(acc_id)
            if pinned:
                return pinned
    proxies = await list_proxies()
    ee_free = sum(1 for p in proxies if not p.get("account_id") and is_fake_tls_ee(p.get("secret")))
    hint = (" Доступны только ee (FakeTLS) прокси — Telethon не поддерживает их SNI-домен, "
            "нужны обычные или dd-прокси из списка tgproxy.pink."
            if ee_free else
            " Добавь прокси во вкладке «🌐 Прокси» (tgproxy.pink / по ссылке / вручную) и проверь их кнопкой 🔍.")
    raise ProxyRequiredError(
        f"⛔ Нет рабочего прокси для аккаунта #{acc_id} — прямое подключение запрещено.{hint}")


async def reserve_free_proxy() -> dict:
    """Pick (but do not assign yet) a free working proxy — for fresh logins
    where the account row does not exist yet."""
    row = await pick_free_proxy()
    if not row:
        raise ProxyRequiredError(
            "⛔ Нет свободного рабочего прокси для входа — добавь прокси во вкладке «🌐 Прокси» "
            "и проверь их кнопкой 🔍. Вход без прокси запрещён, чтобы не светить твой IP.")
    return row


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


TGPROXY_JSON_URL = "https://tgproxy.pink/proxy-list.json"
TGPROXY_MAX_IMPORT = 80


def parse_tgproxy_json(data) -> list[dict]:
    """Parse tgproxy.pink proxy-list.json structure:
    {"lookup": {"<id>": ["tg://proxy?...", checked_at, ping_ms], ...},
     "mtproto": {"proxies": [{"country", "ping_ms", "checked_at",
                              "connect_url": "https://t.me/proxy?..."}]}, ...}
    Returns deduped mtproto items (country/ping filled when available)."""
    items: dict[tuple, dict] = {}

    def add_link(link, country="", ping=None):
        for it in parse_proxy_text(str(link or ""), source="tgproxy.json"):
            if it["protocol"] != "mtproto":
                return
            key = (it["host"].lower(), it["port"], it["secret"])
            cur = items.get(key)
            if cur is None:
                e = dict(it)
                e["country"] = (country or "")[:8].upper()
                e["ping_ms"] = ping
                items[key] = e
            else:
                if country and not cur.get("country"):
                    cur["country"] = country[:8].upper()
                if ping and not cur.get("ping_ms"):
                    cur["ping_ms"] = ping

    def walk(node):
        if isinstance(node, dict):
            url = str(node.get("connect_url") or "")
            if "proxy?" in url and "webproxy" not in url:
                add_link(url, str(node.get("country") or ""), node.get("ping_ms"))
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            if node and isinstance(node[0], str) and "tg://proxy?" in node[0]:
                ping = node[2] if len(node) > 2 and isinstance(node[2], (int, float)) else None
                add_link(node[0], "", ping)
                return
            for v in node:
                walk(v)

    walk(data)
    return list(items.values())


async def _import_parsed(parsed: list) -> int:
    added = 0
    for item in parsed:
        res = await add_proxy(item)
        if res.get("ok") and not res.get("exists"):
            added += 1
    return added


async def import_from_tgproxy_json(url: str = TGPROXY_JSON_URL) -> dict:
    import httpx

    try:
        async with httpx.AsyncClient(timeout=30, follow_redirects=True,
                                     headers={"User-Agent": "Mozilla/5.0"}) as cl:
            r = await cl.get(url)
            r.raise_for_status()
            data = r.json()
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"Не открылся JSON список прокси: {str(e)[:200]}"}
    parsed = parse_tgproxy_json(data)
    # best first: usable-by-Telethon (non-ee) and lowest source ping
    parsed.sort(key=lambda p: (is_fake_tls_ee(p.get("secret")), p.get("ping_ms") or 10 ** 9))
    added = await _import_parsed(parsed[:TGPROXY_MAX_IMPORT])
    ee_total = sum(1 for p in parsed if is_fake_tls_ee(p.get("secret")))
    reply = f"🌐 tgproxy.pink (JSON): найдено {len(parsed)}, новых добавлено: {added}"
    if ee_total:
        reply += (f" · ee FakeTLS в списке: {ee_total} (Telethon не умеет их SNI-домен — "
                  "при автоназначении пропускаются, вручную назначить можно)")
    return {"ok": True, "found": len(parsed), "added": added, "reply": reply}


async def import_from_site(url: str) -> dict:
    import httpx

    url = (url or "").strip()
    if not url:
        return {"ok": False, "error": "Впиши адрес сайта с прокси"}
    if "://" not in url:
        url = "https://" + url
    if "tgproxy.pink" in url:
        return await import_from_tgproxy_json(TGPROXY_JSON_URL)
    is_json = url.lower().split("?")[0].endswith(".json")
    try:
        async with httpx.AsyncClient(timeout=30, follow_redirects=True,
                                     headers={"User-Agent": "Mozilla/5.0"}) as cl:
            r = await cl.get(url)
            r.raise_for_status()
            text = r.text
            data = None
            if is_json:
                try:
                    data = r.json()
                except Exception:
                    data = None
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"Не открылся сайт: {str(e)[:200]}"}
    if data is not None:
        parsed = parse_tgproxy_json(data)
        if parsed:
            added = await _import_parsed(parsed[:TGPROXY_MAX_IMPORT])
            return {"ok": True, "found": len(parsed), "added": added,
                    "reply": f"🌐 JSON: найдено прокси: {len(parsed)}, новых добавлено: {added}"}
    parsed = parse_proxy_text(text, source=url)
    added = await _import_parsed(parsed)
    return {"ok": True, "found": len(parsed), "added": added,
            "reply": f"🌐 На сайте найдено прокси: {len(parsed)}, новых добавлено: {added}"}


async def add_proxy_by_link(link: str) -> dict:
    """Add one proxy from a pasted link (tg://proxy?… / tg://socks?… / t.me/proxy?…)."""
    parsed = parse_proxy_text(str(link or "").strip(), source="link")
    if not parsed:
        return {"ok": False,
                "error": "Не нашёл прокси в ссылке. Нужна ссылка вида tg://proxy?server=…&port=…&secret=… или https://t.me/proxy?…"}
    return await add_proxy(parsed[0])


async def add_proxy_from_qr_image(data: bytes) -> dict:
    """Decode a QR picture (zxing-cpp) and add the proxy it encodes."""
    try:
        import zxingcpp
    except ImportError:
        return {"ok": False, "error": "QR-декодер (zxing-cpp) недоступен в этой сборке — вставь ссылку на прокси текстом."}
    try:
        from PIL import Image
        import io as _io

        img = Image.open(_io.BytesIO(data))
        results = zxingcpp.read_barcodes(img)
        texts = [r.text for r in results if getattr(r, "text", "")]
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"Не получилось прочитать картинку: {str(e)[:200]}"}
    for t in texts:
        if "proxy" in t or "://" in t:
            return await add_proxy_by_link(t)
    return {"ok": False, "error": "QR-код на картинке не найден (или это не ссылка на прокси)."}


async def refresh_tgproxy_periodic(interval: int = 600) -> None:
    """Background loop: refresh the tgproxy.pink JSON pool every ~10 minutes."""
    while True:
        try:
            await import_from_tgproxy_json()
        except Exception:
            pass
        await asyncio.sleep(interval)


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
    """STRICT: verified proxy kwargs for the account, or ProxyRequiredError.
    Never {} (direct) — a direct connection must be impossible by policy."""
    return telethon_kwargs(await ensure_account_proxy(int(account_id or 0)))


async def account_id_for_session(session_file: str) -> int | None:
    if not session_file:
        return None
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
            return None
    return int(acc["id"]) if acc else None


async def client_kwargs_for_session(session_file: str) -> dict:
    acc_id = await account_id_for_session(session_file)
    if not acc_id:
        raise ProxyRequiredError(
            "⛔ Сессия не привязана к аккаунту из базы — не знаю, какой прокси использовать. "
            "Прямое подключение запрещено.")
    return await client_kwargs_for_account(acc_id)


def proxy_label(row: dict | None) -> str:
    if not row:
        return "без прокси"
    proto = "MTProto" if str(row.get("protocol") or "").startswith("mt") else "SOCKS5"
    country = f" [{row['country']}]" if row.get("country") else ""
    ee = " ee" if is_fake_tls_ee(row.get("secret")) else ""
    return f"{proto}{country} {row['host']}:{row['port']}{ee}"
