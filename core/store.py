"""Server-side users, HWID whitelist, permissions, auth tokens, undo history."""
from __future__ import annotations

import asyncio
import hashlib
from contextlib import asynccontextmanager
import json
import os
import time
from typing import Any

import aiosqlite

from config import DB_PATH
from core.security import (
    TOKEN_TTL,
    hash_password,
    make_token,
    normalize_hwid,
    verify_password,
    verify_token,
)


def normalize_ip(ip: str) -> str:
    """Canonical form for session IP binding: all loopback spellings collapse
    to 'local' (the embedded exe server always sees 127.0.0.1/::1)."""
    ip = (ip or "").strip().lower()
    if ip.startswith("::ffff:"):
        ip = ip[len("::ffff:"):]
    if ":" in ip and ip.count(":") == 1 and ip.rsplit(":", 1)[1].isdigit():
        ip = ip.rsplit(":", 1)[0]  # strip port
    if ip in ("127.0.0.1", "::1", "localhost", ""):
        return "local" if ip else ""
    return ip

FEATURES = [
    "web_panel", "ai_chat", "ai_undo", "ai_message",
    "parsing", "campaigns", "warmup", "spam_check", "accounts",
    "settings", "prompt_edit", "users_manage", "hwid_manage",
    "updates", "exe_access", "bot_access", "bot_manage",
]

FOUNDER_FEATURES = set(FEATURES)
ADMIN_FEATURES = set(FEATURES) - {"users_manage", "hwid_manage", "bot_manage"}
USER_FEATURES = {"ai_message", "exe_access", "bot_access"}

DEFAULT_ADMIN_PASSWORD = os.environ.get("FOUNDER_PASSWORD", "NetError2026!")
FOUNDER_LOGIN = os.environ.get("FOUNDER_LOGIN", "JefwixSS")


@asynccontextmanager
async def conn():
    db = await aiosqlite.connect(DB_PATH)
    await db.execute("PRAGMA journal_mode=WAL")
    await db.execute("PRAGMA foreign_keys=ON")
    db.row_factory = aiosqlite.Row
    try:
        yield db
    finally:
        await db.close()


async def init_store() -> None:
    """Create auth/license/undo tables and bootstrap the founder account."""
    async with conn() as db:
        await db.executescript("""
        CREATE TABLE IF NOT EXISTS panel_users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            login TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            role TEXT NOT NULL DEFAULT 'user',
            hwid TEXT,
            tg_id INTEGER,
            enabled INTEGER NOT NULL DEFAULT 1,
            must_change_password INTEGER NOT NULL DEFAULT 0,
            note TEXT DEFAULT '',
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            last_login TEXT
        );

        CREATE TABLE IF NOT EXISTS user_permissions (
            user_id INTEGER NOT NULL,
            feature TEXT NOT NULL,
            allowed INTEGER NOT NULL,
            PRIMARY KEY (user_id, feature),
            FOREIGN KEY (user_id) REFERENCES panel_users(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS auth_tokens (
            token_hash TEXT PRIMARY KEY,
            user_id INTEGER NOT NULL,
            hwid TEXT NOT NULL,
            created_at INTEGER NOT NULL,
            expires_at INTEGER NOT NULL
        );

        CREATE TABLE IF NOT EXISTS ai_actions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            action_type TEXT NOT NULL,
            target TEXT NOT NULL,
            description TEXT NOT NULL,
            before_json TEXT,
            after_json TEXT,
            undone INTEGER NOT NULL DEFAULT 0,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS audit_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            action TEXT NOT NULL,
            detail TEXT NOT NULL,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );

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

        CREATE INDEX IF NOT EXISTS idx_ai_actions_created ON ai_actions(id DESC);
        CREATE INDEX IF NOT EXISTS idx_audit_created ON audit_log(id DESC);
        """)
        # Migration: remember-me sessions bind to the login IP (older builds
        # created auth_tokens without the ip column).
        cur = await db.execute("PRAGMA table_info(auth_tokens)")
        cols = {r[1] for r in await cur.fetchall()}
        if "ip" not in cols:
            await db.execute("ALTER TABLE auth_tokens ADD COLUMN ip TEXT NOT NULL DEFAULT ''")
            await db.commit()
        # Migration: campaigns.translit (send campaign texts in Latin transliteration)
        cur = await db.execute("PRAGMA table_info(campaigns)")
        ccols = {r[1] for r in await cur.fetchall()}
        if ccols and "translit" not in ccols:
            await db.execute("ALTER TABLE campaigns ADD COLUMN translit INTEGER DEFAULT 0")
            await db.commit()
        # Migration: installs from earlier builds seeded the founder as plain
        # "founder" — rename that account to FOUNDER_LOGIN (password/HWID kept).
        await db.execute(
            """UPDATE panel_users SET login=?
               WHERE role='founder' AND lower(login)='founder'
                 AND NOT EXISTS (SELECT 1 FROM panel_users WHERE lower(login)=lower(?))""",
            (FOUNDER_LOGIN, FOUNDER_LOGIN),
        )
        cur = await db.execute("SELECT id FROM panel_users WHERE role='founder' LIMIT 1")
        if not await cur.fetchone():
            await db.execute(
                """INSERT INTO panel_users
                   (login, password_hash, role, enabled, must_change_password, note)
                   VALUES (?, ?, 'founder', 1, 1, 'Первый вход: сменить пароль')""",
                (FOUNDER_LOGIN, hash_password(DEFAULT_ADMIN_PASSWORD)),
            )
            print(f"[auth] Создан основатель: {FOUNDER_LOGIN} / {DEFAULT_ADMIN_PASSWORD} (сменить при первом входе)")
        await db.commit()


async def audit(user_id: int | None, action: str, detail: str = "") -> None:
    async with conn() as db:
        await db.execute(
            "INSERT INTO audit_log (user_id, action, detail) VALUES (?, ?, ?)",
            (user_id, action, detail[:2000]),
        )
        await db.commit()


async def get_user_by_login(login: str) -> dict | None:
    async with conn() as db:
        cur = await db.execute("SELECT * FROM panel_users WHERE lower(login)=lower(?)", (login.strip(),))
        row = await cur.fetchone()
        return dict(row) if row else None


async def get_user(user_id: int) -> dict | None:
    async with conn() as db:
        cur = await db.execute("SELECT * FROM panel_users WHERE id=?", (user_id,))
        row = await cur.fetchone()
        return dict(row) if row else None


async def list_users() -> list[dict]:
    async with conn() as db:
        cur = await db.execute("SELECT * FROM panel_users ORDER BY id")
        rows = [dict(r) for r in await cur.fetchall()]
        for u in rows:
            u["permissions"] = await effective_permissions(u)
        return rows


async def effective_permissions(user: dict) -> dict[str, bool]:
    role = user.get("role", "user")
    base = FOUNDER_FEATURES if role == "founder" else ADMIN_FEATURES if role == "admin" else USER_FEATURES
    perms = {f: (f in base) for f in FEATURES}
    async with conn() as db:
        cur = await db.execute("SELECT feature, allowed FROM user_permissions WHERE user_id=?", (user["id"],))
        for r in await cur.fetchall():
            if r["feature"] in perms:
                perms[r["feature"]] = bool(r["allowed"])
    if not user.get("enabled", 1):
        perms = {f: False for f in FEATURES}
    return perms


async def authenticate(login: str, password: str, hwid: str, bind_hwid: bool = False, ip: str = "") -> dict | None:
    """Validate credentials + hardware whitelist, return signed license token.
    The login IP is bound into the session row: a later password-less resume
    (authenticate_token) is only accepted from that same IP."""
    user = await get_user_by_login(login)
    if not user or not user["enabled"]:
        return None
    if not verify_password(password, user["password_hash"]):
        return None
    hwid = normalize_hwid(hwid)
    if not hwid:
        return None

    bound = normalize_hwid(user.get("hwid") or "")
    if not bound:
        # Founder can bind their own hardware on first login; other roles must be
        # whitelisted by the founder beforehand.
        if not (user["role"] == "founder" and bind_hwid):
            return None
        async with conn() as db:
            await db.execute("UPDATE panel_users SET hwid=? WHERE id=?", (hwid, user["id"]))
            await db.commit()
        await audit(user["id"], "hwid_bind", f"Первая привязка HWID {hwid}")
    elif bound != hwid:
        if user["role"] == "founder" and bind_hwid:
            # Password already verified above. Founder may rebind after a
            # hardware/fingerprint change (e.g. new disk, failed CIM query);
            # every rebind is audited. Regular users stay strictly denied.
            async with conn() as db:
                await db.execute("UPDATE panel_users SET hwid=? WHERE id=?", (hwid, user["id"]))
                await db.commit()
            await audit(user["id"], "hwid_rebind", f"HWID перепривязан: {bound} -> {hwid}")
        else:
            await audit(user["id"], "hwid_denied", f"Попытка входа с {hwid}, ожидался {bound}")
            return None

    token = make_token(user["id"], hwid)
    ip_norm = normalize_ip(ip)
    async with conn() as db:
        await db.execute(
            "INSERT INTO auth_tokens (token_hash, user_id, hwid, created_at, expires_at, ip) VALUES (?,?,?,?,?,?)",
            (hashlib.sha256(token.encode()).hexdigest(), user["id"], hwid, int(time.time()), int(time.time()) + TOKEN_TTL, ip_norm),
        )
        await db.execute("UPDATE panel_users SET last_login=CURRENT_TIMESTAMP WHERE id=?", (user["id"],))
        await db.commit()
    await audit(user["id"], "login", f"Вход с {hwid}, IP {ip_norm or '?'}")
    return {"token": token, "user": user_public(user), "permissions": await effective_permissions(user)}


async def authenticate_token(token: str, hwid: str, ip: str = "") -> dict:
    """Password-less resume of a remembered session ("remember me").

    Accepted ONLY from the same IP the password login happened on. On a
    different IP the saved token is burned and the caller must ask for the
    password again. On success the token is rotated (old one deleted, fresh
    30-day token issued) so a leaked old token stops working immediately.
    Legacy tokens without a bound IP get pinned to the current IP on first
    resume.
    """
    invalid = {"ok": False, "code": "invalid", "error": "Сохранённый вход истёк — введи пароль заново"}
    payload = verify_token(token or "")
    if not payload:
        return invalid
    user = await get_user(int(payload["uid"]))
    if not user or not user["enabled"]:
        return invalid
    if normalize_hwid(payload.get("hwid", "")) != normalize_hwid(hwid):
        return invalid
    token_hash = hashlib.sha256((token or "").encode()).hexdigest()
    async with conn() as db:
        cur = await db.execute("SELECT expires_at, ip FROM auth_tokens WHERE token_hash=?", (token_hash,))
        row = await cur.fetchone()
        if not row:
            return invalid
        if row["expires_at"] < int(time.time()):
            await db.execute("DELETE FROM auth_tokens WHERE token_hash=?", (token_hash,))
            await db.commit()
            return invalid
        stored_ip = normalize_ip(row["ip"] or "")
        current_ip = normalize_ip(ip)
        if stored_ip and current_ip and stored_ip != current_ip:
            await db.execute("DELETE FROM auth_tokens WHERE token_hash=?", (token_hash,))
            await db.commit()
            await audit(user["id"], "ip_changed", f"Попытка входа по сохранённому токену с чужого IP {current_ip} (сессия была на {stored_ip}) — токен отозван")
            return {"ok": False, "code": "ip_changed",
                    "error": "IP-адрес изменился — сохранённый вход отключён, введи пароль"}
        if not stored_ip and current_ip:
            await db.execute("UPDATE auth_tokens SET ip=? WHERE token_hash=?", (current_ip, token_hash))
        # Rotate: burn the presented token, issue a fresh 30-day one.
        await db.execute("DELETE FROM auth_tokens WHERE token_hash=?", (token_hash,))
        new_token = make_token(user["id"], normalize_hwid(payload.get("hwid", "")))
        await db.execute(
            "INSERT INTO auth_tokens (token_hash, user_id, hwid, created_at, expires_at, ip) VALUES (?,?,?,?,?,?)",
            (hashlib.sha256(new_token.encode()).hexdigest(), user["id"],
             normalize_hwid(payload.get("hwid", "")), int(time.time()),
             int(time.time()) + TOKEN_TTL, current_ip or stored_ip),
        )
        await db.commit()
    await audit(user["id"], "token_login", f"Вход по сохранённому токену, IP {current_ip or stored_ip or '?'}")
    return {"ok": True, "token": new_token, "user": user_public(user),
            "permissions": await effective_permissions(user)}


def user_public(user: dict) -> dict:
    return {
        "id": user["id"],
        "login": user["login"],
        "role": user["role"],
        "hwid": user.get("hwid") or "",
        "tg_id": user.get("tg_id"),
        "enabled": bool(user.get("enabled", 1)),
        "must_change_password": bool(user.get("must_change_password", 0)),
        "note": user.get("note") or "",
        "created_at": user.get("created_at"),
        "last_login": user.get("last_login"),
    }


async def resolve_token(token: str, hwid: str) -> tuple[dict, dict] | None:
    """Return (user, permissions) only if token, HWID and flags are all valid."""
    payload = verify_token(token)
    if not payload:
        return None
    user = await get_user(int(payload["uid"]))
    if not user or not user["enabled"]:
        return None
    if normalize_hwid(payload.get("hwid", "")) != normalize_hwid(hwid):
        return None
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    async with conn() as db:
        cur = await db.execute("SELECT expires_at FROM auth_tokens WHERE token_hash=?", (token_hash,))
        row = await cur.fetchone()
        if not row or row["expires_at"] < int(time.time()):
            return None
    return user, await effective_permissions(user)


async def revoke_other_tokens(user_id: int, keep_token: str) -> None:
    """Kill every remembered session of this user except the current one
    (used on password change)."""
    keep_hash = hashlib.sha256((keep_token or "").encode()).hexdigest()
    async with conn() as db:
        await db.execute(
            "DELETE FROM auth_tokens WHERE user_id=? AND token_hash<>?",
            (user_id, keep_hash),
        )
        await db.commit()


async def revoke_token(token: str) -> None:
    async with conn() as db:
        await db.execute("DELETE FROM auth_tokens WHERE token_hash=?", (hashlib.sha256(token.encode()).hexdigest(),))
        await db.commit()


async def create_user(login: str, password: str, role: str, hwid: str = "", tg_id: int | None = None, note: str = "") -> dict:
    hwid = normalize_hwid(hwid)
    async with conn() as db:
        cur = await db.execute(
            """INSERT INTO panel_users (login, password_hash, role, hwid, tg_id, note)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (login.strip().lower(), hash_password(password), role, hwid or None, tg_id, note),
        )
        await db.commit()
        uid = cur.lastrowid
    return user_public(await get_user(uid))


async def update_user(user_id: int, **fields) -> dict | None:
    allowed = {"hwid", "tg_id", "enabled", "note", "role"}
    fields = {k: v for k, v in fields.items() if k in allowed}
    if "hwid" in fields:
        fields["hwid"] = normalize_hwid(fields["hwid"]) or None
    if "enabled" in fields:
        fields["enabled"] = int(bool(fields["enabled"]))
    if fields:
        sql = ", ".join(f"{k}=?" for k in fields)
        async with conn() as db:
            await db.execute(f"UPDATE panel_users SET {sql} WHERE id=?", (*fields.values(), user_id))
            await db.commit()
    return user_public(await get_user(user_id))


async def set_password(user_id: int, password: str, must_change: bool = False) -> None:
    async with conn() as db:
        await db.execute(
            "UPDATE panel_users SET password_hash=?, must_change_password=? WHERE id=?",
            (hash_password(password), int(must_change), user_id),
        )
        await db.commit()


async def set_permission(user_id: int, feature: str, allowed: bool) -> bool:
    if feature not in FEATURES:
        return False
    async with conn() as db:
        await db.execute(
            """INSERT INTO user_permissions (user_id, feature, allowed) VALUES (?, ?, ?)
               ON CONFLICT(user_id, feature) DO UPDATE SET allowed=excluded.allowed""",
            (user_id, feature, int(bool(allowed))),
        )
        await db.commit()
    return True


async def record_ai_action(
    user_id: int | None, action_type: str, target: str,
    description: str, before: Any, after: Any,
) -> int:
    async with conn() as db:
        cur = await db.execute(
            """INSERT INTO ai_actions (user_id, action_type, target, description, before_json, after_json)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (user_id, action_type, target, description,
             json.dumps(before, ensure_ascii=False, default=str),
             json.dumps(after, ensure_ascii=False, default=str)),
        )
        await db.commit()
        return cur.lastrowid


async def list_ai_actions(limit: int = 50) -> list[dict]:
    async with conn() as db:
        cur = await db.execute("SELECT * FROM ai_actions ORDER BY id DESC LIMIT ?", (limit,))
        return [dict(r) for r in await cur.fetchall()]


async def get_ai_action(action_id: int) -> dict | None:
    async with conn() as db:
        cur = await db.execute("SELECT * FROM ai_actions WHERE id=?", (action_id,))
        row = await cur.fetchone()
        return dict(row) if row else None


async def mark_undone(action_id: int) -> None:
    async with conn() as db:
        await db.execute("UPDATE ai_actions SET undone=1 WHERE id=?", (action_id,))
        await db.commit()


async def get_setting(key: str, default: str = "") -> str:
    async with conn() as db:
        cur = await db.execute("SELECT value FROM settings WHERE key=?", (key,))
        row = await cur.fetchone()
        return row["value"] if row and row["value"] is not None else default


async def set_setting(key: str, value: str) -> None:
    async with conn() as db:
        await db.execute(
            """INSERT INTO settings (key, value) VALUES (?, ?)
               ON CONFLICT(key) DO UPDATE SET value=excluded.value""",
            (key, str(value)),
        )
        await db.commit()
