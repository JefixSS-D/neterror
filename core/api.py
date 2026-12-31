"""Unified authenticated API + protection layer for the existing web panel.

Imported by server.py; attaches routes and middleware to app.app.
"""
from __future__ import annotations

import asyncio
import io
import json
import logging
import os
import zipfile
from pathlib import Path

from fastapi import Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from app import app, templates
from config import DB_PATH, MEDIA_DIR, SESSIONS_DIR
from core import store
from core.ai_assistant import handle_message, run_action, undo_action
from core.ai_message import generate_variants
from core.cloudflare_ai import ai_ready
from core.default_prompt import DEFAULT_SYSTEM_PROMPT
from core.security import get_hwid
from core.updater import check_update

OPEN_PATHS = {"/health", "/api/version", "/api/auth/login", "/api/auth/token-login", "/login", "/static"}


def _token_from_request(request: Request) -> str:
    return (
        request.headers.get("X-Auth-Token")
        or request.cookies.get("ne_token")
        or request.query_params.get("token")
        or ""
    )


def _hwid_from_request(request: Request) -> str:
    return request.headers.get("X-HWID") or request.cookies.get("ne_hwid") or get_hwid()


def _client_ip(request: Request) -> str:
    """Client IP for session binding. Behind a proxy/tunnel the first
    X-Forwarded-For hop is the real client; direct connections use the
    socket peer (127.0.0.1 for the embedded exe server)."""
    fwd = (request.headers.get("X-Forwarded-For") or "").split(",")[0].strip()
    if fwd:
        return fwd
    if request.client and request.client.host:
        return request.client.host
    return ""


async def _call_next_safe(request: Request, call_next):
    """Run the endpoint; NEVER leak Starlette's bare 'Internal Server Error'.
    Any unhandled exception becomes a JSON error the GUI can show, with the
    full traceback in server.log for diagnosis."""
    path = request.url.path
    try:
        return await call_next(request)
    except Exception as e:  # noqa: BLE001 - last-resort guard, must not raise
        logging.getLogger("net_error_bot").exception("Unhandled error on %s %s", request.method, path)
        if path.startswith("/api/"):
            return JSONResponse(
                {"ok": False, "error": f"Внутренняя ошибка сервера: {type(e).__name__}: {e}"[:300]},
                status_code=500,
            )
        return Response("Internal Server Error", status_code=500)


@app.middleware("http")
async def auth_guard(request: Request, call_next):
    path = request.url.path
    if path in OPEN_PATHS or any(path.startswith(p + "/") for p in OPEN_PATHS if p != "/login"):
        return await _call_next_safe(request, call_next)

    token = _token_from_request(request)
    hwid = _hwid_from_request(request)
    resolved = await store.resolve_token(token, hwid) if token else None
    if not resolved:
        if path.startswith("/api/"):
            return JSONResponse({"ok": False, "error": "Нужна авторизация / HWID не совпадает"}, status_code=401)
        return RedirectResponse("/login", status_code=303)
    user, perms = resolved
    request.state.user = user
    request.state.perms = perms
    request.state.token = token
    if path.startswith("/api/"):
        # Enforce per-feature permissions centrally — founder toggle applies immediately.
        feature = {
            "ai": "ai_chat", "users": "users_manage", "settings": "settings",
            "sync": "exe_access", "actions": "ai_chat", "bot": "bot_manage",
            "accounts": "accounts", "campaigns": "campaigns", "chats": "parsing",
            "warmup": "warmup", "aichat": "settings", "monitor": "accounts", "proxies": "accounts",
        }.get(path.split("/")[2] if len(path.split("/")) > 2 else "", "")
        if feature and not perms.get(feature):
            return JSONResponse({"ok": False, "error": "Доступ отключён администратором"}, status_code=403)
    return await _call_next_safe(request, call_next)


@app.on_event("startup")
async def core_startup():
    await store.init_store()
    if not await store.get_setting("ai_system_prompt"):
        await store.set_setting("ai_system_prompt", DEFAULT_SYSTEM_PROMPT)

    async def _bg_update_check():
        # NEVER block lifespan startup on a network call: on slow/blocked
        # networks this made the embedded server look frozen for minutes.
        try:
            update = await check_update()
            if update.get("update_available"):
                print(f"[update] Доступна версия {update['latest']} (текущая {update['current']})")
        except Exception:
            pass

    asyncio.create_task(_bg_update_check())
    token = os.environ.get("BOT_TOKEN", "") or await store.get_setting("bot_token")
    if token:
        from core.bot_manager import restart_bot, start_watchdog
        restart_bot(token)
        start_watchdog()

    # Mailings live on the server: resume active campaigns after a restart
    # (VPS/headless runs have no GUI to press "start" again).
    try:
        import aiosqlite

        from config import DB_PATH

        async with aiosqlite.connect(DB_PATH) as db:
            cur = await db.execute("SELECT id FROM campaigns WHERE status='active'")
            active = [int(r[0]) for r in await cur.fetchall()]
        if active:
            import sender

            for cid in active:
                asyncio.create_task(sender.send_campaign(cid))
            print(f"[core] возобновлено активных кампаний на сервере: {len(active)}")
    except Exception as e:  # noqa: BLE001
        print(f"[core] авто-возобновление кампаний пропущено: {e}")

    # Proxy pool auto-refresh from tgproxy.pink JSON (~every 10 minutes);
    # ensure_account_proxy still re-checks liveness before every use.
    try:
        from core import proxies as _prox_mod

        asyncio.create_task(_prox_mod.refresh_tgproxy_periodic(600))
    except Exception:
        pass


@app.get("/health")
async def health():
    return {"ok": True, "service": "net_error_bot", "ai_ready": await ai_ready()}


@app.get("/api/version")
async def api_version():
    return await check_update()


@app.get("/login", response_class=HTMLResponse)
async def login_page(request: Request):
    return templates.TemplateResponse(request, "login.html", {"error": request.query_params.get("error", "")})


@app.post("/api/auth/login")
async def api_login(request: Request):
    data = await request.json()
    res = await store.authenticate(
        str(data.get("login", "")), str(data.get("password", "")),
        str(data.get("hwid") or get_hwid()), bool(data.get("bind_hwid", False)),
        ip=_client_ip(request),
    )
    if not res:
        return JSONResponse({"ok": False, "error": "Неверный логин/пароль или HWID не в базе"}, status_code=401)
    resp = JSONResponse({"ok": True, **res})
    resp.set_cookie("ne_token", res["token"], httponly=True, samesite="lax", max_age=60 * 60 * 24 * 30)
    resp.set_cookie("ne_hwid", res["user"]["hwid"], httponly=True, samesite="lax", max_age=60 * 60 * 24 * 30)
    return resp


@app.post("/api/auth/token-login")
async def api_token_login(request: Request):
    """Password-less resume of a remembered session. Succeeds only from the
    same IP as the original password login; issues a rotated fresh token."""
    data = await request.json()
    token = str(data.get("token") or _token_from_request(request) or "")
    hwid = str(data.get("hwid") or _hwid_from_request(request) or "")
    res = await store.authenticate_token(token, hwid, ip=_client_ip(request))
    if not res.get("ok"):
        return JSONResponse(res, status_code=401)
    resp = JSONResponse(res)
    resp.set_cookie("ne_token", res["token"], httponly=True, samesite="lax", max_age=60 * 60 * 24 * 30)
    resp.set_cookie("ne_hwid", res["user"]["hwid"], httponly=True, samesite="lax", max_age=60 * 60 * 24 * 30)
    return resp


@app.post("/api/auth/logout")
async def api_logout(request: Request):
    await store.revoke_token(_token_from_request(request))
    resp = JSONResponse({"ok": True})
    resp.delete_cookie("ne_token")
    resp.delete_cookie("ne_hwid")
    return resp


@app.get("/api/me")
async def api_me(request: Request):
    return {"ok": True, "user": store.user_public(request.state.user),
            "permissions": request.state.perms, "hwid": _hwid_from_request(request),
            "ai_ready": await ai_ready(), "update": await check_update()}


@app.get("/api/state")
async def api_state(request: Request):
    """Fast poll endpoint: instant reflection of any founder permission change."""
    user = await store.get_user(request.state.user["id"])
    return {"ok": True, "enabled": bool(user and user["enabled"]),
            "permissions": await store.effective_permissions(user or request.state.user),
            "must_change_password": bool(user and user["must_change_password"])}


@app.post("/api/ai/chat")
async def api_ai_chat(request: Request):
    data = await request.json()
    if not request.state.perms.get("ai_chat"):
        return JSONResponse({"ok": False, "error": "ИИ отключён"}, status_code=403)
    return await handle_message(request.state.user, request.state.perms,
                                str(data.get("message", "")), data.get("history"))


@app.post("/api/actions/run")
async def api_run_action(request: Request):
    data = await request.json()
    return await run_action(request.state.user, request.state.perms,
                            str(data.get("action_type", "none")), data.get("args", {}),
                            str(data.get("description", "")))


@app.get("/api/ai/actions")
async def api_ai_actions(request: Request):
    return {"ok": True, "actions": await store.list_ai_actions(50)}


@app.post("/api/ai/undo")
async def api_ai_undo(request: Request):
    if not request.state.perms.get("ai_undo"):
        return JSONResponse({"ok": False, "error": "Откат отключён"}, status_code=403)
    data = await request.json()
    return await undo_action(request.state.user["id"], int(data.get("action_id", 0)))


@app.get("/api/prompt")
async def api_get_prompt(request: Request):
    return {"ok": True, "prompt": await store.get_setting("ai_system_prompt", DEFAULT_SYSTEM_PROMPT),
            "model": await store.get_setting("cf_ai_model", "@cf/meta/llama-3.3-70b-instruct-fp8-fast")}


@app.post("/api/prompt")
async def api_set_prompt(request: Request):
    if not request.state.perms.get("prompt_edit"):
        return JSONResponse({"ok": False, "error": "Редактирование промпта отключено"}, status_code=403)
    data = await request.json()
    return await run_action(request.state.user, request.state.perms, "set_prompt",
                            {"prompt": str(data.get("prompt", ""))}, "Изменение промпта ИИ")


@app.post("/api/ai/message")
async def api_ai_message(request: Request):
    if not request.state.perms.get("ai_message"):
        return JSONResponse({"ok": False, "error": "Генерация сообщений отключена"}, status_code=403)
    data = await request.json()
    variants = await generate_variants(
        str(data.get("base", "")), int(data.get("count", 3)),
        str(data.get("style", "дружелюбно")), str(data.get("alphabet", "mixed")),
        float(data.get("intensity", 0.35)),
    )
    return {"ok": True, "variants": variants}


@app.get("/api/users")
async def api_users(request: Request):
    if not request.state.perms.get("users_manage"):
        return JSONResponse({"ok": False, "error": "Только основатель"}, status_code=403)
    return {"ok": True, "users": await store.list_users(), "features": store.FEATURES}


@app.post("/api/users")
async def api_create_user(request: Request):
    data = await request.json()
    return await run_action(request.state.user, request.state.perms, "create_user", data, "Создание пользователя")


@app.post("/api/users/{user_id}/update")
async def api_update_user(user_id: int, request: Request):
    data = await request.json()
    data["login"] = (await store.get_user(user_id))["login"]
    return await run_action(request.state.user, request.state.perms, "update_user", data, "Обновление пользователя")


@app.post("/api/users/{user_id}/permission")
async def api_set_permission(user_id: int, request: Request):
    data = await request.json()
    target = await store.get_user(user_id)
    if not target:
        return {"ok": False, "reply": "Пользователь не найден"}
    return await run_action(request.state.user, request.state.perms, "set_permission",
                            {"login": target["login"], "feature": data.get("feature"),
                             "allowed": data.get("allowed", True)}, "Изменение права")


@app.post("/api/password")
async def api_change_password(request: Request):
    data = await request.json()
    old = str(data.get("old_password", ""))
    new = str(data.get("new_password", ""))
    user = request.state.user
    from core.security import verify_password
    if not verify_password(old, user["password_hash"]) or len(new) < 8:
        return {"ok": False, "error": "Старый пароль неверен или новый короче 8 символов"}
    await store.set_password(user["id"], new, must_change=False)
    # Remembered sessions on other devices/IPs die; this session keeps working.
    await store.revoke_other_tokens(user["id"], _token_from_request(request))
    await store.audit(user["id"], "change_password", "Пароль изменён")
    return {"ok": True, "reply": "✅ Пароль изменён"}


@app.get("/api/sync/download")
async def api_sync_download(request: Request):
    """Download server data.db + sessions on login, only for whitelisted HWID."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        if Path(DB_PATH).exists():
            z.write(DB_PATH, "data.db")
        sessions = Path(SESSIONS_DIR)
        if sessions.exists():
            for f in sessions.iterdir():
                if f.is_file():
                    z.write(f, f"sessions/{f.name}")
    return Response(buf.getvalue(), media_type="application/zip",
                    headers={"Content-Disposition": "attachment; filename=net_error_data.zip"})


@app.post("/api/check-update")
async def api_check_update(request: Request):
    return await check_update(force=True)


@app.get("/api/bot/status")
async def api_bot_status(request: Request):
    if not request.state.perms.get("bot_manage"):
        return JSONResponse({"ok": False, "error": "Только основатель"}, status_code=403)
    return {"ok": True, **await __import__("core.bot_manager", fromlist=["bot_status"]).bot_status()}


@app.post("/api/bot/create")
async def api_bot_create(request: Request):
    if not request.state.perms.get("bot_manage"):
        return JSONResponse({"ok": False, "error": "Только основатель"}, status_code=403)
    data = await request.json()
    return await __import__("core.bot_manager", fromlist=["create_bot_via_botfather"]).create_bot_via_botfather(
        str(data.get("display_name", "")), str(data.get("username", ""))
    )


@app.post("/api/bot/auto-replace")
async def api_bot_auto(request: Request):
    if not request.state.perms.get("bot_manage"):
        return JSONResponse({"ok": False, "error": "Только основатель"}, status_code=403)
    data = await request.json()
    await store.set_setting("bot_auto_replace", "1" if data.get("enabled", True) else "0")
    return {"ok": True, "reply": "✅ Автозамена бота обновлена"}


@app.post("/api/bot/restart")
async def api_bot_restart(request: Request):
    if not request.state.perms.get("bot_manage"):
        return JSONResponse({"ok": False, "error": "Только основатель"}, status_code=403)
    token = await store.get_setting("bot_token")
    if token:
        from core.bot_manager import restart_bot
        restart_bot(token)
    return {"ok": True, "reply": "✅ Telegram-бот перезапущен"}


@app.get("/api/accounts")
async def api_accounts_list(request: Request):
    import aiosqlite

    from config import DB_PATH

    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute("SELECT * FROM accounts ORDER BY id DESC")
        rows = await cur.fetchall()
    from core import proxies as _prox

    accounts = []
    for r in rows:
        d = dict(r)
        px = await _prox.proxy_for_account(int(d["id"]))
        d["proxy"] = ({"id": px["id"], "protocol": px["protocol"], "host": px["host"],
                       "port": px["port"], "status": px["status"],
                       "country": px.get("country") or "", "latency_ms": px.get("latency_ms")} if px else None)
        accounts.append(d)
    return {"ok": True, "accounts": accounts}


@app.post("/api/accounts/qr/start")
async def api_accounts_qr_start(request: Request):
    from core import tg_accounts

    try:
        return {"ok": True, **await tg_accounts.start_qr()}
    except Exception as e:  # noqa: BLE001 - shown in the GUI
        return JSONResponse({"ok": False, "error": str(e)[:300]}, status_code=400)


@app.get("/api/accounts/login/status")
async def api_accounts_login_status(request: Request):
    from core import tg_accounts

    try:
        return {"ok": True, **await tg_accounts.get_status(request.query_params.get("id", ""))}
    except KeyError as e:
        return JSONResponse({"ok": False, "error": str(e), "status": "error"}, status_code=404)


@app.post("/api/accounts/login/password")
async def api_accounts_login_password(request: Request):
    from core import tg_accounts

    data = await request.json()
    try:
        return {"ok": True, **await tg_accounts.submit_password(str(data.get("id", "")), str(data.get("password", "")))}
    except KeyError as e:
        return JSONResponse({"ok": False, "error": str(e), "status": "error"}, status_code=404)
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"ok": False, "error": str(e)[:300], "status": "error"}, status_code=400)


@app.post("/api/accounts/phone/start")
async def api_accounts_phone_start(request: Request):
    from core import tg_accounts

    data = await request.json()
    try:
        return {"ok": True, **await tg_accounts.start_phone(str(data.get("phone", "")))}
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"ok": False, "error": str(e)[:300]}, status_code=400)


@app.post("/api/accounts/{account_id}/relogin")
async def api_accounts_relogin(account_id: int, request: Request):
    """Reset this account's local session so the next login goes through its
    proxy (backs the «Перезайти» home-IP-risk warning in the GUI)."""
    from core import tg_accounts

    res = await tg_accounts.relogin_account(account_id)
    if not res.get("ok"):
        return JSONResponse(res, status_code=400)
    return res


@app.post("/api/accounts/login/code")
async def api_accounts_login_code(request: Request):
    from core import tg_accounts

    data = await request.json()
    try:
        return {"ok": True, **await tg_accounts.submit_code(str(data.get("id", "")), str(data.get("code", "")))}
    except KeyError as e:
        return JSONResponse({"ok": False, "error": str(e), "status": "error"}, status_code=404)
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"ok": False, "error": str(e)[:300], "status": "error"}, status_code=400)


@app.post("/api/accounts/{account_id}/delete")
async def api_accounts_delete(request: Request, account_id: int):
    import aiosqlite

    from config import DB_PATH

    session_file = None
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT session_file FROM accounts WHERE id=?", (account_id,))
        row = await cur.fetchone()
        if row:
            session_file = row[0]
        await db.execute("DELETE FROM accounts WHERE id=?", (account_id,))
        await db.commit()
    if session_file:
        for candidate in (Path(session_file), Path(str(session_file) + ".session")):
            try:
                if candidate.is_file():
                    candidate.unlink()
            except Exception:
                pass
    return {"ok": True, "reply": "Аккаунт удалён"}


@app.post("/api/accounts/{account_id}/check-spam")
async def api_accounts_check_spam(request: Request, account_id: int):
    """Live check via @SpamBot: the account messages the bot and we return
    its verdict right away (usually a few seconds), instead of the old
    fire-and-forget task whose failures were invisible in the GUI."""
    import spam_check

    try:
        res = await asyncio.wait_for(spam_check.check_spam(account_id), timeout=90)
    except asyncio.TimeoutError:
        return JSONResponse(
            {"ok": False, "error": "Проверка затянулась дольше 90 секунд — попробуй ещё раз"},
            status_code=504,
        )
    if not res.get("ok"):
        return JSONResponse(res, status_code=400)
    return res


@app.get("/api/campaigns")
async def api_campaigns_list(request: Request):
    import aiosqlite

    from config import DB_PATH

    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute("SELECT * FROM campaigns ORDER BY id DESC LIMIT 100")
        rows = await cur.fetchall()
    return {"ok": True, "campaigns": [dict(r) for r in rows]}


@app.get("/api/campaigns/texts")
async def api_campaigns_texts(request: Request):
    """Saved mailing texts: DB templates + per-account ИИ-переписка texts."""
    import json as _json

    import aiosqlite
    import database as legacy_db

    from config import DB_PATH

    try:
        templates = [{"id": int(t[0]), "text": t[1]} for t in await legacy_db.get_templates(active_only=False)]
    except Exception:
        templates = []
    aichat = []
    try:
        async with aiosqlite.connect(DB_PATH) as db:
            db.row_factory = aiosqlite.Row
            cur = await db.execute("SELECT key, value FROM settings WHERE key LIKE 'aichat_cfg_%'")
            cfgs = await cur.fetchall()
            cur = await db.execute("SELECT id, phone FROM accounts")
            phones = {int(r["id"]): (r["phone"] or "") for r in await cur.fetchall()}
        for r in cfgs:
            try:
                aid = int(str(r["key"]).rsplit("_", 1)[-1])
                cfg = _json.loads(r["value"] or "{}")
            except Exception:
                continue
            text = (cfg.get("text") or "").strip()
            if text:
                aichat.append({"account_id": aid, "phone": phones.get(aid, ""),
                               "text": text, "handler": cfg.get("handler") or "",
                               "image_name": cfg.get("image_name") or ""})
    except Exception:
        pass
    return {"ok": True, "templates": templates, "aichat": aichat}


@app.post("/api/campaigns/create")
async def api_campaigns_create(request: Request):
    import aiosqlite
    import database as legacy_db
    import sender
    from core import tg_accounts

    data = await request.json()
    texts = [str(t).strip() for t in (data.get("texts") or []) if str(t).strip()]
    account_ids = [int(x) for x in (data.get("account_ids") or [])]
    if not texts:
        return JSONResponse({"ok": False, "error": "Добавь хотя бы один текст рассылки"}, status_code=400)
    try:
        await tg_accounts._cfg()  # validates api_id/api_hash before starting anything
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"ok": False, "error": str(e)[:300]}, status_code=400)

    from config import DB_PATH

    template_ids: list[int] = []
    async with aiosqlite.connect(DB_PATH) as db:
        for text in texts:
            cur = await db.execute("INSERT INTO templates (text) VALUES (?)", (text,))
            template_ids.append(int(cur.lastrowid))
        await db.commit()
    cid = await legacy_db.save_campaign(
        str(data.get("name") or "Кампания")[:100],
        str(data.get("handler") or "").strip(),
        ",".join(str(i) for i in account_ids),
        ",".join(str(i) for i in template_ids),
        translit=max(0, min(2, int(data.get("translit") or 0))),
    )
    await legacy_db.set_campaign_status(cid, "active")
    asyncio.create_task(sender.send_campaign(cid))
    return {"ok": True, "id": cid, "reply": f"✅ Кампания #{cid} создана и запущена"}


@app.post("/api/campaigns/{campaign_id}/start")
async def api_campaigns_start(request: Request, campaign_id: int):
    import database as legacy_db
    import sender

    await legacy_db.set_campaign_status(campaign_id, "active")
    asyncio.create_task(sender.send_campaign(campaign_id))
    return {"ok": True, "reply": f"✅ Кампания #{campaign_id} запущена"}


@app.post("/api/campaigns/{campaign_id}/stop")
async def api_campaigns_stop(request: Request, campaign_id: int):
    import database as legacy_db

    await legacy_db.set_campaign_status(campaign_id, "paused")
    return {"ok": True, "reply": f"⏸ Кампания #{campaign_id} остановлена"}


@app.post("/api/campaigns/test-send")
async def api_campaigns_test_send(request: Request):
    import sender

    data = await request.json()
    try:
        account_id = int(data.get("account_id") or 0)
    except (TypeError, ValueError):
        account_id = 0
    target = str(data.get("target") or "").strip()
    text = str(data.get("text") or "").strip()
    if not account_id:
        return JSONResponse({"ok": False, "error": "Выбери аккаунт-отправитель"}, status_code=400)
    if not target:
        return JSONResponse({"ok": False, "error": "Укажи, кому отправить тест (@username или ID)"}, status_code=400)
    if not text:
        return JSONResponse({"ok": False, "error": "Добавь текст рассылки"}, status_code=400)
    res = await sender.test_send(account_id, target, text, int(data.get("translit") or 0))
    if not res.get("ok"):
        return JSONResponse(res, status_code=400)
    return res


@app.get("/api/chats")
async def api_chats_list(request: Request):
    import aiosqlite

    from config import DB_PATH

    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute("SELECT * FROM chats ORDER BY members_count DESC LIMIT 300")
        rows = await cur.fetchall()
    return {"ok": True, "chats": [dict(r) for r in rows]}


@app.get("/api/warmup/status")
async def api_warmup_status(request: Request):
    """Warmup state per account + recent warmup log (web-panel parity for the exe tab)."""
    import aiosqlite

    from config import DB_PATH

    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='proxies'")
        has_px = await cur.fetchone()
        px_existing = set()
        if has_px:
            cur = await db.execute("PRAGMA table_info(proxies)")
            px_existing = {r[1] for r in await cur.fetchall()}
        cur = await db.execute("PRAGMA table_info(accounts)")
        acc_cols = {r[1] for r in await cur.fetchall()}
        risk_col = ("COALESCE(a.direct_ip_risk, 0) AS direct_ip_risk,"
                    if "direct_ip_risk" in acc_cols else "0 AS direct_ip_risk,")
        if has_px:
            def _sub(col, alias, empty):
                return (f"(SELECT {col} FROM proxies WHERE account_id=a.id ORDER BY id DESC LIMIT 1) AS {alias},"
                        if col in px_existing else f"{empty} AS {alias},")

            px_cols = ("(SELECT host FROM proxies WHERE account_id=a.id ORDER BY id DESC LIMIT 1) AS proxy_host,"
                       " (SELECT port FROM proxies WHERE account_id=a.id ORDER BY id DESC LIMIT 1) AS proxy_port,"
                       " (SELECT protocol FROM proxies WHERE account_id=a.id ORDER BY id DESC LIMIT 1) AS proxy_protocol,"
                       + _sub("country", "proxy_country", "''")
                       + _sub("latency_ms", "proxy_latency", "0")
                       + _sub("status", "proxy_status", "''"))
        else:
            px_cols = ("'' AS proxy_host, 0 AS proxy_port, '' AS proxy_protocol, '' AS proxy_country,"
                       " 0 AS proxy_latency, '' AS proxy_status,")
        cur = await db.execute(f"""
            SELECT a.id, a.phone, a.status AS acc_status,
                   COALESCE(w.day, 1) AS day,
                   COALESCE(w.actions_today, 0) AS actions,
                   COALESCE(w.status, 'cold') AS warm_status,
                   w.last_action_at, w.last_full_warmup_date,
                   {risk_col}
                   {px_cols}
                   1 AS _one
            FROM accounts a LEFT JOIN warmup w ON a.id = w.account_id
            ORDER BY a.id
        """)
        accounts = [dict(r) for r in await cur.fetchall()]
        cur = await db.execute("SELECT * FROM warmup_logs ORDER BY id DESC LIMIT 60")
        logs = [dict(r) for r in await cur.fetchall()]
    import warmup as _w

    running = getattr(_w, "_WARMUP_RUNNING", set()) or set()
    paused_set = getattr(_w, "_WARMUP_PAUSED", set()) or set()
    stopped_set = getattr(_w, "_WARMUP_STOP", set()) or set()
    for a in accounts:
        plan = _w.DAY_PLANS.get(int(a["day"]), _w.DAY_PLANS[7])
        a["plan_name"] = plan["name"]
        a["limit"] = plan.get("limit") or 0
        a["running"] = int(a["id"]) in running
        a["paused"] = int(a["id"]) in paused_set
        a["stopped"] = int(a["id"]) in stopped_set
        a["proxy_label"] = (f"{a.get('proxy_host')}:{a.get('proxy_port')}"
                            if a.get("proxy_host") else "")
    phones = {a["id"]: a["phone"] for a in accounts}
    for lg in logs:
        lg["phone"] = phones.get(lg["account_id"], "?")
    screens = {}
    try:
        import database as _dbmod

        screens = {str(k): v for k, v in (await _dbmod.load_warmup_screens()).items()}
    except Exception:
        screens = {}
    try:
        for _aid, _st in _w.screens_snapshot().items():
            screens[str(_aid)] = _st
    except Exception:
        pass
    return {"ok": True, "accounts": accounts, "logs": logs, "screens": screens}


@app.post("/api/warmup/start")
async def api_warmup_start(request: Request):
    import aiosqlite
    import warmup as w
    from config import DB_PATH

    data = await request.json()
    aid = data.get("account_id")
    if aid:
        async with aiosqlite.connect(DB_PATH) as db:
            cur = await db.execute("SELECT phone FROM accounts WHERE id=?", (int(aid),))
            row = await cur.fetchone()
        if not row:
            return JSONResponse({"ok": False, "error": "Аккаунт не найден"}, status_code=404)
        asyncio.create_task(w.warmup_account(int(aid)))
        return {"ok": True, "reply": f"🔥 Прогрев {row[0]} запущен — лог обновляется ниже"}
    asyncio.create_task(w.warmup_all())
    return {"ok": True, "reply": "🔥 Прогрев всех аккаунтов запущен — лог обновляется ниже"}


@app.post("/api/warmup/control")
async def api_warmup_control(request: Request):
    """Pause / resume / stop a single account's warmup run (GUI phone modal)."""
    import warmup as w

    data = await request.json()
    aid = int(data.get("account_id") or 0)
    action = str(data.get("action") or "")
    if not aid:
        return JSONResponse({"ok": False, "error": "Не указан аккаунт"}, status_code=400)
    if action == "pause":
        w.pause_warmup(aid)
        return {"ok": True, "reply": "⏸ Прогрев поставлен на паузу"}
    if action == "resume":
        w.resume_warmup(aid)
        return {"ok": True, "reply": "▶ Прогрев продолжен"}
    if action == "stop":
        w.stop_warmup(aid)
        return {"ok": True, "reply": "⏹ Прогрев остановлен"}
    return JSONResponse({"ok": False, "error": "Неизвестное действие"}, status_code=400)


# ===== Живой прогрев в веб-панели: HTML-телефоны + SSE (v1.3.0, часть 2 плана) =====
# Embedded desktop server binds 127.0.0.1; every route below sits behind the
# same token auth + "warmup" permission as the rest of the panel (no OPEN_PATHS).

@app.get("/warmup-live", response_class=HTMLResponse)
async def warmup_live_page(request: Request):
    """Live warmup phones page (the desktop Tk slot cannot paint WebView2)."""
    if not request.state.perms.get("warmup"):
        return HTMLResponse("<h3>Доступ к живому прогреву отключён администратором</h3>", status_code=403)
    return templates.TemplateResponse(request, "warmup_live.html", {
        "user": store.user_public(request.state.user),
    })


@app.get("/api/warmup/media/{rel:path}")
async def api_warmup_media(request: Request, rel: str):
    """Cached avatars/photos for the live phones (same files the exe cached)."""
    import pathlib as _pl

    from fastapi.responses import FileResponse

    import warmup as _w

    base = _pl.Path(_w._SCREEN_CACHE_DIR).resolve()
    target = (base / rel).resolve()
    if target != base and base not in target.parents:
        return JSONResponse({"ok": False, "error": "Недопустимый путь"}, status_code=400)
    if not target.is_file():
        return JSONResponse({"ok": False, "error": "Файл не найден"}, status_code=404)
    return FileResponse(str(target))


@app.get("/api/warmup/events")
async def api_warmup_events(request: Request):
    """SSE stream: full /api/warmup/status payload whenever screens/logs change."""
    import asyncio as _asyncio
    import hashlib as _hashlib
    import json as _json

    from fastapi.responses import StreamingResponse

    async def _gen():
        last_hash = ""
        idle = 0
        while True:
            try:
                payload = await api_warmup_status(request)
                blob = _json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
                digest = _hashlib.sha256(blob.encode("utf-8")).hexdigest()
                if digest != last_hash:
                    last_hash = digest
                    idle = 0
                    yield f"data: {blob}\n\n"
                else:
                    idle += 1
                    if idle >= 30:  # ~15 s heartbeat
                        idle = 0
                        yield ": ping\n\n"
            except _asyncio.CancelledError:
                break
            except Exception:
                yield ": retry\n\n"  # transient DB hiccup must not kill the stream
            await _asyncio.sleep(0.5)

    return StreamingResponse(
        _gen(), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# ===== ИИ-переписка аккаунта (вкладка «💬 ИИ-переписка» в exe) =====
# Per-account intro text + image + conversation prompt. Saves go through
# run_action("set_setting") so every change is audited and undoable.

def _aichat_forbidden(request: Request):
    if request.state.perms.get("settings"):
        return None
    return JSONResponse({"ok": False, "error": "Настройки доступны только основателю/админу"}, status_code=403)


@app.get("/api/aichat/settings")
async def api_aichat_settings(request: Request):
    from core import ai_handoff

    denied = _aichat_forbidden(request)
    if denied:
        return denied
    try:
        account_id = int(request.query_params.get("account_id") or 0)
    except ValueError:
        account_id = 0
    if not account_id or not await ai_handoff.account_exists(account_id):
        return JSONResponse({"ok": False, "error": "Аккаунт не найден"}, status_code=404)
    return {"ok": True, "account_id": account_id, "config": await ai_handoff.get_config(account_id)}


@app.post("/api/aichat/settings")
async def api_aichat_save(request: Request):
    from core import ai_handoff

    denied = _aichat_forbidden(request)
    if denied:
        return denied
    data = await request.json()
    try:
        account_id = int(data.get("account_id") or 0)
    except (TypeError, ValueError):
        account_id = 0
    if not account_id or not await ai_handoff.account_exists(account_id):
        return JSONResponse({"ok": False, "error": "Аккаунт не найден"}, status_code=404)
    cfg, err = ai_handoff.validate_config(data.get("config") or {})
    if err:
        return JSONResponse({"ok": False, "error": err}, status_code=400)
    res = await run_action(request.state.user, request.state.perms, "set_setting",
                           {"key": ai_handoff.cfg_key(account_id),
                            "value": json.dumps(cfg, ensure_ascii=False)},
                           f"Настройки ИИ-переписки аккаунта #{account_id}")
    if not res.get("ok"):
        return JSONResponse({"ok": False, "error": res.get("reply", "Не удалось сохранить")}, status_code=403)
    return {"ok": True, "reply": f"✅ Настройки ИИ-переписки аккаунта #{account_id} сохранены (откат — в «ИИ-ассистент»)",
            "config": cfg}


@app.post("/api/aichat/image")
async def api_aichat_image(request: Request):
    import base64

    from core import ai_handoff

    denied = _aichat_forbidden(request)
    if denied:
        return denied
    data = await request.json()
    try:
        account_id = int(data.get("account_id") or 0)
    except (TypeError, ValueError):
        account_id = 0
    if not account_id or not await ai_handoff.account_exists(account_id):
        return JSONResponse({"ok": False, "error": "Аккаунт не найден"}, status_code=404)
    try:
        raw = base64.b64decode(str(data.get("data_base64") or ""), validate=True)
    except Exception:
        return JSONResponse({"ok": False, "error": "Не получилось прочитать картинку"}, status_code=400)
    rel, name, err = ai_handoff.save_image_bytes(account_id, str(data.get("filename") or ""), raw)
    if err:
        return JSONResponse({"ok": False, "error": err}, status_code=400)
    return {"ok": True, "image": rel, "image_name": name}


@app.post("/api/aichat/send")
async def api_aichat_send(request: Request):
    from core import ai_handoff

    denied = _aichat_forbidden(request)
    if denied:
        return denied
    data = await request.json()
    try:
        account_id = int(data.get("account_id") or 0)
    except (TypeError, ValueError):
        account_id = 0
    if not account_id or not await ai_handoff.account_exists(account_id):
        return JSONResponse({"ok": False, "error": "Аккаунт не найден"}, status_code=404)
    try:
        res = await asyncio.wait_for(ai_handoff.send_intro(account_id, str(data.get("target") or "")), timeout=90)
    except asyncio.TimeoutError:
        return JSONResponse({"ok": False, "error": "Отправка затянулась дольше 90 секунд — попробуй ещё раз"}, status_code=504)
    if not res.get("ok"):
        return JSONResponse(res, status_code=400)
    return res


@app.post("/api/aichat/reply")
async def api_aichat_reply(request: Request):
    from core import ai_handoff

    denied = _aichat_forbidden(request)
    if denied:
        return denied
    data = await request.json()
    try:
        account_id = int(data.get("account_id") or 0)
    except (TypeError, ValueError):
        account_id = 0
    if not account_id or not await ai_handoff.account_exists(account_id):
        return JSONResponse({"ok": False, "error": "Аккаунт не найден"}, status_code=404)
    history = data.get("history") if isinstance(data.get("history"), list) else []
    res = await ai_handoff.generate_reply(account_id, str(data.get("message") or data.get("incoming_text") or ""), history)
    if not res.get("ok"):
        return JSONResponse(res, status_code=400)
    return res


# ===== Мониторинг аккаунтов/переписок (вкладка «🛰 Мониторинг» в exe) =====

def _monitor_forbidden(request: Request):
    if request.state.perms.get("accounts"):
        return None
    return JSONResponse({"ok": False, "error": "Мониторинг доступен по праву «Аккаунты»"}, status_code=403)


def _int_param(request: Request, name: str) -> int:
    try:
        return int(request.query_params.get(name) or 0)
    except ValueError:
        return 0


@app.get("/api/monitor/accounts")
async def api_monitor_accounts(request: Request):
    from core import monitor

    denied = _monitor_forbidden(request)
    if denied:
        return denied
    return await monitor.list_accounts_stats()


@app.get("/api/monitor/conversations")
async def api_monitor_conversations(request: Request):
    from core import monitor

    denied = _monitor_forbidden(request)
    if denied:
        return denied
    return await monitor.list_conversations(_int_param(request, "account_id") or None)


@app.get("/api/monitor/thread")
async def api_monitor_thread(request: Request):
    from core import monitor

    denied = _monitor_forbidden(request)
    if denied:
        return denied
    res = await monitor.get_thread(_int_param(request, "account_id"),
                                   str(request.query_params.get("user_id") or ""))
    if not res.get("ok"):
        return JSONResponse(res, status_code=400)
    return res


@app.post("/api/monitor/stage")
async def api_monitor_stage(request: Request):
    from core import monitor

    denied = _monitor_forbidden(request)
    if denied:
        return denied
    data = await request.json()
    try:
        account_id = int(data.get("account_id") or 0)
    except (TypeError, ValueError):
        account_id = 0
    res = await monitor.set_stage(account_id, str(data.get("user_id") or ""), str(data.get("stage") or "auto"))
    if not res.get("ok"):
        return JSONResponse(res, status_code=400)
    return res


@app.get("/api/monitor/logs")
async def api_monitor_logs(request: Request):
    from core import monitor

    denied = _monitor_forbidden(request)
    if denied:
        return denied
    res = await monitor.unified_logs(str(request.query_params.get("kind") or "all"),
                                     _int_param(request, "account_id") or None,
                                     _int_param(request, "limit") or 80)
    if not res.get("ok"):
        return JSONResponse(res, status_code=400)
    return res


@app.get("/api/monitor/dialogs")
async def api_monitor_dialogs(request: Request):
    from core import monitor

    denied = _monitor_forbidden(request)
    if denied:
        return denied
    res = await monitor.list_dialogs(_int_param(request, "account_id"),
                                     _int_param(request, "limit") or 80)
    if not res.get("ok"):
        return JSONResponse(res, status_code=400)
    return res


@app.get("/api/monitor/chat")
async def api_monitor_chat(request: Request):
    from core import monitor

    denied = _monitor_forbidden(request)
    if denied:
        return denied
    res = await monitor.get_chat_messages(_int_param(request, "account_id"),
                                          _int_param(request, "peer_id"),
                                          _int_param(request, "limit") or 60)
    if not res.get("ok"):
        return JSONResponse(res, status_code=400)
    return res


@app.post("/api/monitor/chat/send")
async def api_monitor_chat_send(request: Request):
    from core import monitor

    denied = _monitor_forbidden(request)
    if denied:
        return denied
    data = await request.json()
    res = await monitor.send_chat_message(int(data.get("account_id") or 0),
                                          int(data.get("peer_id") or 0),
                                          str(data.get("text") or ""))
    if not res.get("ok"):
        return JSONResponse(res, status_code=400)
    return res


@app.post("/api/monitor/chat/edit")
async def api_monitor_chat_edit(request: Request):
    from core import monitor

    denied = _monitor_forbidden(request)
    if denied:
        return denied
    data = await request.json()
    res = await monitor.edit_chat_message(int(data.get("account_id") or 0),
                                          int(data.get("peer_id") or 0),
                                          int(data.get("message_id") or 0),
                                          str(data.get("text") or ""))
    if not res.get("ok"):
        return JSONResponse(res, status_code=400)
    return res


@app.post("/api/monitor/chat/delete")
async def api_monitor_chat_delete(request: Request):
    from core import monitor

    denied = _monitor_forbidden(request)
    if denied:
        return denied
    data = await request.json()
    res = await monitor.delete_chat_messages(int(data.get("account_id") or 0),
                                             int(data.get("peer_id") or 0),
                                             data.get("message_ids") or [])
    if not res.get("ok"):
        return JSONResponse(res, status_code=400)
    return res


def _proxies_forbidden(request: Request):
    if request.state.perms.get("accounts"):
        return None
    return JSONResponse({"ok": False, "error": "Прокси доступны по праву «Аккаунты»"}, status_code=403)


@app.get("/api/proxies")
async def api_proxies_list(request: Request):
    from core import proxies

    denied = _proxies_forbidden(request)
    if denied:
        return denied
    return {"ok": True, "proxies": await proxies.list_proxies()}


@app.post("/api/proxies/add")
async def api_proxies_add(request: Request):
    from core import proxies

    denied = _proxies_forbidden(request)
    if denied:
        return denied
    res = await proxies.add_proxy(await request.json())
    if not res.get("ok"):
        return JSONResponse(res, status_code=400)
    return res


@app.post("/api/proxies/delete")
async def api_proxies_delete(request: Request):
    from core import proxies

    denied = _proxies_forbidden(request)
    if denied:
        return denied
    data = await request.json()
    return await proxies.delete_proxy(int(data.get("id") or 0))


@app.post("/api/proxies/assign")
async def api_proxies_assign(request: Request):
    from core import proxies

    denied = _proxies_forbidden(request)
    if denied:
        return denied
    data = await request.json()
    res = await proxies.assign_proxy(int(data.get("id") or 0), int(data.get("account_id") or 0))
    if not res.get("ok"):
        return JSONResponse(res, status_code=400)
    return res


@app.post("/api/proxies/check")
async def api_proxies_check(request: Request):
    from core import proxies

    denied = _proxies_forbidden(request)
    if denied:
        return denied
    data = await request.json()
    if data.get("id"):
        res = await proxies.check_proxy(int(data["id"]))
    else:
        res = await proxies.check_all()
    if not res.get("ok"):
        return JSONResponse(res, status_code=400)
    return res


@app.post("/api/proxies/parse")
async def api_proxies_parse(request: Request):
    from core import proxies

    denied = _proxies_forbidden(request)
    if denied:
        return denied
    data = await request.json()
    res = await proxies.import_from_site(str(data.get("url") or ""))
    if not res.get("ok"):
        return JSONResponse(res, status_code=400)
    return res


@app.post("/api/proxies/add-link")
async def api_proxies_add_link(request: Request):
    from core import proxies

    denied = _proxies_forbidden(request)
    if denied:
        return denied
    data = await request.json()
    res = await proxies.add_proxy_by_link(str(data.get("link") or ""))
    if not res.get("ok"):
        return JSONResponse(res, status_code=400)
    return res


@app.post("/api/proxies/qr-add")
async def api_proxies_qr_add(request: Request):
    import base64

    from core import proxies

    denied = _proxies_forbidden(request)
    if denied:
        return denied
    data = await request.json()
    try:
        raw = base64.b64decode(str(data.get("image_b64") or ""))
    except Exception:
        return JSONResponse({"ok": False, "error": "Битый base64 картинки"}, status_code=400)
    if not raw:
        return JSONResponse({"ok": False, "error": "Пустая картинка"}, status_code=400)
    res = await proxies.add_proxy_from_qr_image(raw)
    if not res.get("ok"):
        return JSONResponse(res, status_code=400)
    return res


@app.post("/api/proxies/refresh-tgproxy")
async def api_proxies_refresh_tgproxy(request: Request):
    from core import proxies

    denied = _proxies_forbidden(request)
    if denied:
        return denied
    res = await proxies.import_from_tgproxy_json()
    if not res.get("ok"):
        return JSONResponse(res, status_code=400)
    return res


@app.get("/panel/users", response_class=HTMLResponse)
async def panel_users_page(request: Request):
    if not request.state.perms.get("users_manage"):
        return HTMLResponse("<h3>Доступ только для основателя</h3>", status_code=403)
    return templates.TemplateResponse(request, "panel_users.html", {
        "users": await store.list_users(), "features": store.FEATURES,
        "user": store.user_public(request.state.user),
    })
