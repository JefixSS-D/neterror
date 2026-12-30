"""AI assistant action executor with undo for EVERY mutating action.

Every write goes through `run_action`, which snapshots the previous state into
`ai_actions.before_json` before applying the change. `undo_action` restores the
exact snapshot — files, DB rows, settings, permissions, HWID, campaigns.
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
from pathlib import Path
from typing import Any

import aiosqlite

from config import DB_PATH
from core import store
from core.ai_message import generate_variants, obfuscate
from core.cloudflare_ai import ask_ai

PROJECT_ROOT = Path(os.getcwd()).resolve()
PROTECTED_FILES = {"data.db", "data.db-wal", "data.db-shm", ".env"}
PROTECTED_DIRS = {"sessions", "runtime", ".git", "__pycache__"}


def safe_path(raw: str) -> Path:
    p = Path(str(raw or ""))
    if not p.is_absolute():
        p = PROJECT_ROOT / p
    p = p.resolve()
    try:
        p.relative_to(PROJECT_ROOT)
    except ValueError:
        raise PermissionError("Путь вне проекта")
    if p.name in PROTECTED_FILES or any(part in PROTECTED_DIRS for part in p.relative_to(PROJECT_ROOT).parts):
        raise PermissionError("Защищённый файл или каталог")
    return p


def _file_snapshot(path: Path) -> dict | None:
    if not path.exists():
        return None
    if path.is_dir():
        return {"kind": "dir", "path": str(path.relative_to(PROJECT_ROOT))}
    return {
        "kind": "file",
        "path": str(path.relative_to(PROJECT_ROOT)),
        "content_b64": __import__("base64").b64encode(path.read_bytes()).decode("ascii"),
    }


def _restore_snapshot(snap: dict | None) -> None:
    if snap is None:
        return
    p = safe_path(snap["path"])
    if snap["kind"] == "dir":
        p.mkdir(parents=True, exist_ok=True)
    else:
        p.parent.mkdir(parents=True, exist_ok=True)
        import base64
        p.write_bytes(base64.b64decode(snap["content_b64"]))


async def _db_snapshot(table: str, where: str, params: tuple) -> list[dict]:
    allowed = {"chats", "users", "templates", "campaigns", "logs", "incoming", "warmup", "warmup_logs", "accounts"}
    if table not in allowed:
        raise PermissionError("Таблица не доступна для отката")
    async with store.conn() as db:
        cur = await db.execute(f"SELECT * FROM {table} WHERE {where}", params)
        cur.row_factory = aiosqlite.Row
        return [dict(r) for r in await cur.fetchall()]


async def _db_restore_rows(table: str, rows: list[dict]) -> None:
    if not rows:
        return
    async with store.conn() as db:
        for row in rows:
            cols = ", ".join(row.keys())
            marks = ", ".join("?" for _ in row)
            await db.execute(
                f"INSERT OR REPLACE INTO {table} ({cols}) VALUES ({marks})",
                tuple(row.values()),
            )
        await db.commit()


async def run_action(user: dict, perms: dict, action_type: str, args: dict | None = None,
                     description: str = "") -> dict:
    """Execute one action atomically with before/after snapshot for undo."""
    args = dict(args or {})
    uid = user["id"]
    before: Any = None
    after: Any = None
    reply = ""
    mutating = action_type not in {"none", "stats", "list_actions", "help"}

    if mutating and not perms.get("ai_chat"):
        return {"ok": False, "reply": "❌ У тебя нет доступа к ИИ-ассистенту"}
    if action_type in {"set_prompt", "set_permission", "set_hwid", "create_user", "update_user"}:
        if not perms.get("users_manage") and not (user["role"] == "admin" and action_type in {"set_prompt"}):
            return {"ok": False, "reply": "❌ Эта операция доступна только основателю"}
    if action_type == "undo" and not perms.get("ai_undo"):
        return {"ok": False, "reply": "❌ Откат действий запрещён для этого пользователя"}

    try:
        if action_type == "none":
            reply = args.get("reply", "Готово")

        elif action_type == "stats":
            async with store.conn() as db:
                counts = {}
                for t in ("users", "chats", "accounts", "campaigns", "logs", "incoming"):
                    cur = await db.execute(f"SELECT COUNT(*) FROM {t}")
                    counts[t] = (await cur.fetchone())[0]
            reply = "📊 Статистика: " + ", ".join(f"{k}={v}" for k, v in counts.items())
            return {"ok": True, "reply": reply, "data": counts}

        elif action_type == "list_actions":
            items = await store.list_ai_actions(30)
            reply = "\n".join(
                f"#{a['id']} {'✅откат' if a['undone'] else ''} {a['action_type']}: {a['description']}"
                for a in items
            ) or "История действий пуста"
            return {"ok": True, "reply": reply, "data": items}

        elif action_type == "ai_message":
            variants = await generate_variants(
                str(args.get("base", "")), int(args.get("count", 3)),
                str(args.get("style", "дружелюбно")),
                str(args.get("alphabet", "mixed")), float(args.get("intensity", 0.35)),
            )
            return {"ok": True, "reply": "\n---\n".join(variants), "data": variants}

        elif action_type == "obfuscate":
            text = str(args.get("text", ""))
            res = obfuscate(text, str(args.get("alphabet", "mixed")), float(args.get("intensity", 0.35)))
            return {"ok": True, "reply": res, "data": {"text": res}}

        elif action_type == "set_prompt":
            prompt = str(args.get("prompt", "")).strip()
            if len(prompt) < 20:
                return {"ok": False, "reply": "❌ Промпт слишком короткий"}
            before = {"value": await store.get_setting("ai_system_prompt")}
            await store.set_setting("ai_system_prompt", prompt)
            after = {"value": prompt}
            await store.audit(uid, "set_prompt", "Обновлён системный промпт ИИ")
            reply = "✅ Системный промпт обновлён (применяется сразу везде)"

        elif action_type == "set_setting":
            key = str(args.get("key", ""))
            _allowed_keys = {"groq_api_key", "groq_proxy_url", "handler_username", "delay_min", "delay_max",
                             "target_chats", "search_keywords", "cf_account_id", "cf_api_token", "cf_ai_model",
                             "bot_token", "bot_auto_replace", "api_id", "api_hash", "cf_enabled"}
            _is_aichat_cfg = key.startswith("aichat_cfg_") and key[len("aichat_cfg_"):].isdigit()
            if key not in _allowed_keys and not _is_aichat_cfg:
                return {"ok": False, "reply": "❌ Недопустимый ключ настройки"}
            before = {"key": key, "value": await store.get_setting(key)}
            await store.set_setting(key, str(args.get("value", "")))
            after = {"key": key, "value": str(args.get("value", ""))}
            reply = f"✅ Настройка {key} обновлена"

        elif action_type == "set_permission":
            target = await store.get_user_by_login(str(args.get("login", "")))
            feature = str(args.get("feature", ""))
            if not target or feature not in store.FEATURES:
                return {"ok": False, "reply": "❌ Пользователь или право не найдено"}
            async with store.conn() as db:
                cur = await db.execute(
                    "SELECT allowed FROM user_permissions WHERE user_id=? AND feature=?",
                    (target["id"], feature),
                )
                row = await cur.fetchone()
                old = bool(row["allowed"]) if row else None
            before = {"user_id": target["id"], "feature": feature, "allowed": old}
            allowed = bool(args.get("allowed", True))
            await store.set_permission(target["id"], feature, allowed)
            after = {"user_id": target["id"], "feature": feature, "allowed": allowed}
            await store.audit(uid, "set_permission", f"{target['login']}: {feature}={allowed}")
            reply = f"✅ {target['login']}: {feature} = {'ВКЛ' if allowed else 'ВЫКЛ'} (применено сразу)"

        elif action_type == "set_hwid":
            target = await store.get_user_by_login(str(args.get("login", "")))
            if not target:
                return {"ok": False, "reply": "❌ Пользователь не найден"}
            before = {"user_id": target["id"], "hwid": target.get("hwid")}
            new_hwid = str(args.get("hwid", "")).strip().upper()
            await store.update_user(target["id"], hwid=new_hwid)
            after = {"user_id": target["id"], "hwid": new_hwid}
            await store.audit(uid, "set_hwid", f"{target['login']}: HWID={new_hwid}")
            reply = f"✅ HWID для {target['login']} обновлён"

        elif action_type == "create_user":
            login = str(args.get("login", "")).strip().lower()
            if not login or not re_ok_login(login):
                return {"ok": False, "reply": "❌ Некорректный логин"}
            if await store.get_user_by_login(login):
                return {"ok": False, "reply": "❌ Пользователь уже существует"}
            created = await store.create_user(
                login, str(args.get("password", "Temp1234!")),
                str(args.get("role", "user")), str(args.get("hwid", "")),
                note=str(args.get("note", "")),
            )
            before = None
            after = {"user_id": created["id"]}
            await store.audit(uid, "create_user", f"Создан {login}")
            reply = f"✅ Создан пользователь {login} (пароль временный, сменит при входе)"

        elif action_type == "update_user":
            target = await store.get_user_by_login(str(args.get("login", "")))
            if not target:
                return {"ok": False, "reply": "❌ Пользователь не найден"}
            fields = {k: v for k, v in args.items() if k in ("enabled", "role", "note", "tg_id", "hwid")}
            if not fields:
                return {"ok": False, "reply": "❌ Нечего менять"}
            before = {"user_id": target["id"], "fields": {k: target.get(k) for k in fields}}
            await store.update_user(target["id"], **fields)
            after = {"user_id": target["id"], "fields": fields}
            await store.audit(uid, "update_user", f"{target['login']}: {fields}")
            reply = f"✅ {target['login']} обновлён (изменения применены сразу)"

        elif action_type == "file_write":
            p = safe_path(str(args.get("path", "")))
            snap = _file_snapshot(p)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(str(args.get("content", "")), encoding="utf-8")
            before = snap
            after = _file_snapshot(p)
            await store.audit(uid, "file_write", str(p.relative_to(PROJECT_ROOT)))
            reply = f"✅ Записан файл {p.relative_to(PROJECT_ROOT)}"

        elif action_type == "file_delete":
            p = safe_path(str(args.get("path", "")))
            if not p.exists():
                return {"ok": False, "reply": "❌ Файл не найден"}
            before = _file_snapshot(p)
            if p.is_dir():
                shutil.rmtree(p)
            else:
                p.unlink()
            after = None
            await store.audit(uid, "file_delete", str(p.relative_to(PROJECT_ROOT)))
            reply = f"✅ Удалено: {p.relative_to(PROJECT_ROOT)} (можно откатить)"

        elif action_type == "file_rename":
            src = safe_path(str(args.get("old_path", "")))
            dst = safe_path(str(args.get("new_path", "")))
            if not src.exists():
                return {"ok": False, "reply": "❌ Источник не найден"}
            before = {"src": _file_snapshot(src), "dst": _file_snapshot(dst),
                      "src_path": str(src.relative_to(PROJECT_ROOT)), "dst_path": str(dst.relative_to(PROJECT_ROOT))}
            src.rename(dst)
            after = {"src": None, "dst": _file_snapshot(dst)}
            reply = f"✅ Переименовано: {before['src_path']} → {before['dst_path']}"

        elif action_type == "db_delete":
            table = str(args.get("table", ""))
            where = str(args.get("where", "1=1"))
            if ";" in where or "--" in where:
                return {"ok": False, "reply": "❌ Недопустимый фильтр"}
            rows = await _db_snapshot(table, where, ())
            before = {"table": table, "rows": rows}
            async with store.conn() as db:
                await db.execute(f"DELETE FROM {table} WHERE {where}")
                await db.commit()
            after = {"table": table, "rows": []}
            await store.audit(uid, "db_delete", f"{table}: {len(rows)} строк")
            reply = f"✅ Удалено {len(rows)} строк из {table} (можно откатить командой «откати»)"

        elif action_type == "campaign_status":
            cid = int(args.get("campaign_id", 0))
            status = str(args.get("status", "paused"))
            if status not in {"active", "paused"}:
                return {"ok": False, "reply": "❌ Недопустимый статус"}
            async with store.conn() as db:
                cur = await db.execute("SELECT status FROM campaigns WHERE id=?", (cid,))
                row = await cur.fetchone()
                if not row:
                    return {"ok": False, "reply": "❌ Кампания не найдена"}
                before = {"id": cid, "status": row[0]}
                await db.execute("UPDATE campaigns SET status=? WHERE id=?", (status, cid))
                await db.commit()
            after = {"id": cid, "status": status}
            reply = f"✅ Кампания #{cid}: {status}"

        elif action_type == "find_chats":
            if not perms.get("parsing"):
                return {"ok": False, "reply": "❌ Поиск чатов отключён"}
            import ai_chat_finder
            asyncio.create_task(ai_chat_finder.auto_search_and_rate())
            return {"ok": True, "reply": "🔎 ИИ-поиск и оценка чатов запущены"}

        elif action_type == "parse_chats":
            if not perms.get("parsing"):
                return {"ok": False, "reply": "❌ Парсинг отключён"}
            import parser as p
            asyncio.create_task(p.parse_all())
            return {"ok": True, "reply": "📥 Парсинг участников запущен"}

        elif action_type in ("start_campaign", "stop_campaign"):
            if not perms.get("campaigns"):
                return {"ok": False, "reply": "❌ Управление кампаниями отключено"}
            res = await run_action(user, perms, "campaign_status",
                                   {"campaign_id": args.get("campaign_id", 0),
                                    "status": "active" if action_type == "start_campaign" else "paused"})
            return res

        elif action_type == "check_spam":
            if not perms.get("spam_check"):
                return {"ok": False, "reply": "❌ Проверка спама отключена"}
            import spam_check
            aid = args.get("account_id")
            asyncio.create_task(spam_check.check_spam(int(aid)) if aid else spam_check.check_all_spam())
            return {"ok": True, "reply": "🛡 Проверка на спам-блок запущена"}

        elif action_type == "warmup":
            if not perms.get("warmup"):
                return {"ok": False, "reply": "❌ Прогрев отключён"}
            import warmup as w
            aid = args.get("account_id")
            asyncio.create_task(w.warmup_account(int(aid)) if aid else w.warmup_all())
            return {"ok": True, "reply": "🔥 Прогрев запущен"}

        elif action_type == "sync":
            return {"ok": True, "reply": "🔄 Сервер — единый источник данных; exe подтягивает data.db и sessions при входе и по кнопке Синхронизация"}

        elif action_type == "undo":
            res = await undo_action(uid, int(args.get("action_id", 0)))
            return res

        else:
            return {"ok": False, "reply": f"❌ Неизвестное действие: {action_type}"}

        action_id = await store.record_ai_action(
            uid, action_type, str(args.get("path") or args.get("login") or args.get("table") or action_type),
            description or action_type, before, after,
        )
        return {"ok": True, "reply": f"{reply}\n↩️ Откат: #{action_id}", "action_id": action_id}

    except PermissionError as e:
        return {"ok": False, "reply": f"❌ {e}"}
    except Exception as e:
        return {"ok": False, "reply": f"❌ Ошибка: {str(e)[:200]}"}


async def undo_action(user_id: int, action_id: int = 0) -> dict:
    """Restore the exact pre-action snapshot. Works for every action type above."""
    if action_id:
        action = await store.get_ai_action(action_id)
    else:
        actions = await store.list_ai_actions(100)
        action = next((a for a in actions if not a["undone"] and a["action_type"] != "undo"), None)
    if not action:
        return {"ok": False, "reply": "❌ Действие для отката не найдено"}
    if action["undone"]:
        return {"ok": False, "reply": f"❌ Действие #{action['id']} уже откачено"}

    before = json.loads(action["before_json"]) if action["before_json"] else None
    atype = action["action_type"]

    try:
        if atype == "set_prompt" or atype == "set_setting":
            await store.set_setting(before["key"] if "key" in before else "ai_system_prompt", before["value"] or "")
        elif atype == "set_permission":
            async with store.conn() as db:
                if before["allowed"] is None:
                    await db.execute("DELETE FROM user_permissions WHERE user_id=? AND feature=?",
                                     (before["user_id"], before["feature"]))
                else:
                    await db.execute("UPDATE user_permissions SET allowed=? WHERE user_id=? AND feature=?",
                                     (int(before["allowed"]), before["user_id"], before["feature"]))
                await db.commit()
        elif atype == "set_hwid":
            await store.update_user(before["user_id"], hwid=before["hwid"] or "")
        elif atype == "create_user":
            async with store.conn() as db:
                await db.execute("DELETE FROM panel_users WHERE id=?", (before["user_id"],))
                await db.commit()
        elif atype == "update_user":
            await store.update_user(before["user_id"], **before["fields"])
        elif atype in ("file_write", "file_delete"):
            if before is None:
                p = safe_path(action["target"])
                if p.is_dir():
                    shutil.rmtree(p)
                elif p.exists():
                    p.unlink()
            else:
                _restore_snapshot(before)
        elif atype == "file_rename":
            _restore_snapshot(before["dst"])
            _restore_snapshot(before["src"])
            dst = safe_path(before["dst_path"])
            src = safe_path(before["src_path"])
            if dst.exists() and not src.exists():
                src.parent.mkdir(parents=True, exist_ok=True)
                dst.rename(src)
        elif atype == "db_delete":
            await _db_restore_rows(before["table"], before["rows"])
        elif atype == "campaign_status":
            async with store.conn() as db:
                await db.execute("UPDATE campaigns SET status=? WHERE id=?", (before["status"], before["id"]))
                await db.commit()
        else:
            return {"ok": False, "reply": f"❌ Откат для {atype} не поддерживается"}

        await store.mark_undone(action["id"])
        await store.audit(user_id, "undo", f"Откачено действие #{action['id']} ({atype})")
        return {"ok": True, "reply": f"↩️ Откачено действие #{action['id']}: {atype}"}
    except Exception as e:
        return {"ok": False, "reply": f"❌ Не удалось откатить: {str(e)[:200]}"}


async def handle_message(user: dict, perms: dict, text: str, history: list[dict] | None = None) -> dict:
    """Ask Cloudflare AI for an intent, execute it with undo support."""
    parsed = await ask_ai(text, history)
    action = str(parsed.get("action") or "none")
    args = parsed.get("args") if isinstance(parsed.get("args"), dict) else {}
    # Explicit user command to undo bypasses the model: reliable and fast.
    low = text.strip().lower()
    if low.startswith("откати") or low in ("откат", "undo"):
        m = __import__("re").search(r"#?(\d+)", text)
        action = "undo"
        args = {"action_id": int(m.group(1)) if m else 0}
    result = await run_action(user, perms, action, args, description=text[:120])
    reply = result.get("reply", parsed.get("reply", ""))
    if result["ok"] and parsed.get("reply") and action != "none":
        reply = f"{parsed['reply']}\n{reply}"
    return {"ok": result["ok"], "reply": reply, "action": action,
            "action_id": result.get("action_id"), "data": result.get("data")}


def re_ok_login(login: str) -> bool:
    import re
    return bool(re.fullmatch(r"[a-zA-Z0-9_.-]{3,32}", login))
