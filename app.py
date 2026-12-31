from fastapi import FastAPI, Request, Form
from fastapi.responses import HTMLResponse, RedirectResponse, StreamingResponse
from fastapi.templating import Jinja2Templates
from fastapi.staticfiles import StaticFiles
from telethon import TelegramClient
from telethon.errors import SessionPasswordNeededError, PhoneCodeInvalidError
from datetime import datetime, timedelta
import database as db
import asyncio
import csv
import io
import os
import time

from core.paths import SESSIONS_DIR, resource_path

app = FastAPI()
app.mount("/static", StaticFiles(directory=str(resource_path("static"))), name="static")
templates = Jinja2Templates(directory=str(resource_path("templates")))

parsing_active = False
campaigns_active = {}
login_sessions = {}


async def _account_id_by_phone(phone):
    try:
        async with db.aiosqlite.connect(db.DB_PATH) as c:
            c.row_factory = db.aiosqlite.Row
            cur = await c.execute("SELECT id FROM accounts WHERE phone=?", (phone,))
            r = await cur.fetchone()
            return int(r["id"]) if r else None
    except Exception:
        return None


async def _pin_login_proxy(phone, session):
    """Pin the proxy used for this web login to the account + clear IP-risk."""
    try:
        from core import proxies as _proxies
        pid = session.get("proxy_id")
        aid = session.get("account_id") or await _account_id_by_phone(phone)
        if pid and aid:
            await _proxies.assign_proxy(int(pid), int(aid))
        if aid:
            async with db.aiosqlite.connect(db.DB_PATH) as c:
                if session.get("session_file"):
                    await c.execute(
                        "UPDATE accounts SET direct_ip_risk=0, session_file=? WHERE id=?",
                        (session["session_file"], int(aid)))
                else:
                    await c.execute("UPDATE accounts SET direct_ip_risk=0 WHERE id=?", (int(aid),))
                await c.commit()
    except Exception:
        pass
warmup_active = {}

@app.on_event("startup")
async def startup():
    await db.init_db()
    os.makedirs("sessions", exist_ok=True)

# ===== ДАШБОРД =====
@app.get("/", response_class=HTMLResponse)
async def index(request: Request):
    chats = await db.get_chats()
    users = await db.get_unsent_users(limit=10)
    logs = await db.get_logs(limit=10)
    return templates.TemplateResponse(request, "index.html", {
        "chats": chats, "users": users, "logs": logs
    })

# ===== АККАУНТЫ =====
@app.get("/accounts", response_class=HTMLResponse)
async def accounts_page(request: Request):
    accounts = await db.get_all_accounts()
    return templates.TemplateResponse(request, "accounts.html", {
        "accounts": accounts
    })

@app.post("/accounts/login/start")
async def login_start(request: Request, phone: str = Form(...)):
    global login_sessions
    phone = phone.strip()
    if not phone.startswith("+"):
        phone = "+" + phone

    cfg = await db.get_all_settings()
    api_id = int(cfg["api_id"])
    api_hash = cfg["api_hash"]

    safe_name = phone.replace("+", "").replace(" ", "").replace("-", "")
    session_file = os.path.join(SESSIONS_DIR, f"acc_{safe_name}")

    os.makedirs(SESSIONS_DIR, exist_ok=True)

    from core import proxies as _proxies
    _acc_id = await _account_id_by_phone(phone)
    try:
        _proxy_row = await (_proxies.ensure_account_proxy(_acc_id) if _acc_id else _proxies.reserve_free_proxy())
    except _proxies.ProxyRequiredError as e:
        return RedirectResponse(f"/accounts?error={e}", status_code=303)
    client = TelegramClient(session_file, api_id, api_hash, **_proxies.telethon_kwargs(_proxy_row))
    await client.connect()

    try:
        sent = await client.send_code_request(phone)
        login_sessions[phone] = {
            "client": client,
            "phone_code_hash": sent.phone_code_hash,
            "session_file": session_file,
            "step": "code",
            "proxy_id": _proxy_row["id"],
            "account_id": _acc_id,
        }
        print(f"[login] код отправлен на {phone}")
        return templates.TemplateResponse(request, "accounts_login_code.html", {
            "phone": phone
        })
    except Exception as e:
        print(f"[login] ошибка: {e}")
        try:
            await client.disconnect()
        except:
            pass
        return RedirectResponse(f"/accounts?error={e}", status_code=303)

@app.post("/accounts/login/code")
async def login_code(request: Request, phone: str = Form(...), code: str = Form(...)):
    global login_sessions
    phone = phone.strip()
    if not phone.startswith("+"):
        phone = "+" + phone

    session = login_sessions.get(phone)
    if not session:
        return RedirectResponse("/accounts?error=Сессия не найдена", status_code=303)

    client = session["client"]
    try:
        await client.sign_in(
            phone=phone,
            code=code.strip(),
            phone_code_hash=session["phone_code_hash"]
        )
        await db.save_account(phone, session["session_file"])
        await _pin_login_proxy(phone, session)
        await client.disconnect()
        del login_sessions[phone]
        return RedirectResponse("/accounts?success=Аккаунт добавлен", status_code=303)

    except SessionPasswordNeededError:
        session["step"] = "password"
        return templates.TemplateResponse(request, "accounts_login_password.html", {
            "phone": phone
        })

    except PhoneCodeInvalidError:
        return templates.TemplateResponse(request, "accounts_login_code.html", {
            "phone": phone, "error": "Неверный код"
        })

    except Exception as e:
        print(f"[login] ошибка: {e}")
        try:
            await client.disconnect()
        except:
            pass
        if phone in login_sessions:
            del login_sessions[phone]
        return RedirectResponse(f"/accounts?error={e}", status_code=303)

@app.post("/accounts/login/password")
async def login_password(request: Request, phone: str = Form(...), password: str = Form(...)):
    global login_sessions
    phone = phone.strip()
    if not phone.startswith("+"):
        phone = "+" + phone

    session = login_sessions.get(phone)
    if not session:
        return RedirectResponse("/accounts?error=Сессия не найдена", status_code=303)

    client = session["client"]
    try:
        await client.sign_in(password=password)
        await db.save_account(phone, session["session_file"])
        await _pin_login_proxy(phone, session)
        await client.disconnect()
        del login_sessions[phone]
        return RedirectResponse("/accounts?success=Аккаунт добавлен", status_code=303)

    except Exception as e:
        print(f"[login] 2FA ошибка: {e}")
        return templates.TemplateResponse(request, "accounts_login_password.html", {
            "phone": phone, "error": f"Ошибка: {e}"
        })

@app.post("/accounts/{account_id}/check-spam")
async def check_spam_route(account_id: int):
    import spam_check
    asyncio.create_task(spam_check.check_spam(account_id))
    return RedirectResponse("/accounts?success=Проверка спама запущена", status_code=303)

@app.post("/accounts/check-all-spam")
async def check_all_spam_route():
    import spam_check
    asyncio.create_task(spam_check.check_all_spam())
    return RedirectResponse("/accounts?success=Проверка запущена", status_code=303)

# ===== ЧАТЫ =====
@app.get("/chats", response_class=HTMLResponse)
async def chats_page(request: Request):
    chats = await db.get_chats()
    return templates.TemplateResponse(request, "chats.html", {
        "chats": chats
    })

@app.post("/chats/parse")
async def run_parse():
    global parsing_active
    if parsing_active:
        return RedirectResponse("/chats?warning=Парсинг уже идёт", status_code=303)
    parsing_active = True
    import parser as p
    asyncio.create_task(_parse_wrapper(p))
    return RedirectResponse("/chats?success=Парсинг запущен", status_code=303)

async def _parse_wrapper(p):
    global parsing_active
    try:
        await p.parse_all()
    except Exception as e:
        print(f"[app] парсинг упал: {e}")
    finally:
        parsing_active = False

@app.post("/chats/search")
async def run_search(keyword: str = Form(...)):
    import parser as p
    async def do_search():
        cfg = await db.get_all_settings()
        api_id = int(cfg["api_id"])
        api_hash = cfg["api_hash"]
        acc = await db.get_active_account()
        if not acc:
            return
        session_path = acc[2]
        if not session_path.startswith("sessions/"):
            session_path = f"sessions/{session_path}"
        from core import proxies as _proxies
        try:
            _kw = await _proxies.client_kwargs_for_account(acc[0])
        except _proxies.ProxyRequiredError as e:
            print(f"[search] {e}")
            return
        client = TelegramClient(session_path, api_id, api_hash, **_kw)
        await client.start()
        await p.search_chats(client, keyword)
        await client.disconnect()
    asyncio.create_task(do_search())
    return RedirectResponse("/chats?success=Поиск запущен", status_code=303)

# ===== ИИ-ПОИСК ЧАТОВ =====
@app.post("/ai/find-chats")
async def ai_find_chats():
    import ai_chat_finder
    asyncio.create_task(ai_chat_finder.auto_search_and_rate())
    return RedirectResponse("/chats?success=ИИ-поиск запущен", status_code=303)

@app.post("/ai/find-and-add")
async def ai_find_and_add():
    import ai_chat_finder
    asyncio.create_task(ai_chat_finder.ai_rate_and_add_to_settings())
    return RedirectResponse("/chats?success=ИИ-поиск запущен", status_code=303)

# ===== ИИ-ЧАТ С ФАЙЛАМИ =====
@app.get("/ai-chat", response_class=HTMLResponse)
async def ai_chat_page(request: Request):
    return templates.TemplateResponse(request, "ai_chat.html", {})

@app.post("/ai-chat/send")
async def ai_chat_send(request: Request):
    data = await request.json()
    message = data.get("message", "")
    history = data.get("history", [])

    import file_agent
    loop = asyncio.get_event_loop()
    response = await loop.run_in_executor(None, file_agent.process_message, message, history)

    return {"response": response}

# ===== ЮЗЕРЫ =====
@app.get("/users", response_class=HTMLResponse)
async def users_page(request: Request, page: int = 1):
    per_page = 500
    offset = (page - 1) * per_page
    users = await db.get_unsent_users_page(offset=offset, limit=per_page)
    total = await db.count_users()
    total_pages = max(1, (total + per_page - 1) // per_page)
    return templates.TemplateResponse(request, "users.html", {
        "users": users, "q": "", "page": page,
        "total_pages": total_pages, "total": total
    })

@app.get("/users/search", response_class=HTMLResponse)
async def users_search(request: Request, q: str = "", page: int = 1):
    query = q.strip()
    per_page = 500
    offset = (page - 1) * per_page
    if query:
        users = await db.search_users_page(query, offset=offset, limit=per_page)
        total = await db.count_search_users(query)
    else:
        users = await db.get_unsent_users_page(offset=offset, limit=per_page)
        total = await db.count_users()
    total_pages = max(1, (total + per_page - 1) // per_page)
    return templates.TemplateResponse(request, "users.html", {
        "users": users, "q": q, "page": page,
        "total_pages": total_pages, "total": total
    })

@app.post("/users/add")
async def add_user_manual(username: str = Form(...), first_name: str = Form(""), last_name: str = Form("")):
    username = username.lstrip("@").strip()
    if username:
        fake_id = -int(time.time())
        await db.save_user(user_id=fake_id, username=username, first_name=first_name, last_name=last_name, source_chat="manual")
        return RedirectResponse("/users?success=Пользователь добавлен", status_code=303)
    return RedirectResponse("/users?error=Введите username", status_code=303)

@app.post("/users/{user_id}/send")
async def send_to_user(user_id: str):
    import random
    async with db.aiosqlite.connect(db.DB_PATH) as conn:
        cur = await conn.execute("SELECT * FROM users WHERE user_id=?", (str(user_id),))
        user = await cur.fetchone()
    if not user or not user[2]:
        return RedirectResponse("/users?error=Юзер не найден", status_code=303)
    username = user[2]
    cfg = await db.get_all_settings()
    acc = await db.get_active_account()
    if not acc:
        return RedirectResponse("/users?error=Нет активных аккаунтов", status_code=303)
    api_id = int(cfg["api_id"])
    api_hash = cfg["api_hash"]
    handler = cfg.get("handler_username", "@handler")
    templates_list = await db.get_templates()
    if not templates_list:
        templates_list = [(None, "🎁 За подарком: {handler}", 1)]
    text = random.choice(templates_list)[1].replace("{handler}", handler)
    session_path = acc[2]
    if not session_path.startswith("sessions/"):
        session_path = f"sessions/{session_path}"
    try:
        from core import proxies as _proxies
        client = TelegramClient(session_path, api_id, api_hash, **await _proxies.client_kwargs_for_account(acc[0]))
        await client.start()
        await client.send_message(username, text)
        await client.disconnect()
        await db.mark_sent(user_id)
        await db.inc_sent_today(acc[0])
        await db.log_send(acc[0], user_id, text, "ok")
        return RedirectResponse("/users?success=Сообщение отправлено", status_code=303)
    except Exception as e:
        await db.log_send(acc[0], user_id, text, "error", str(e))
        return RedirectResponse(f"/users?error={e}", status_code=303)

@app.get("/users/export")
async def export_users():
    users = await db.get_unsent_users(limit=100000)
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["user_id", "username", "first_name", "last_name", "source_chat", "sent"])
    for u in users:
        writer.writerow(u)
    output.seek(0)
    return StreamingResponse(iter([output.getvalue()]), media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=users.csv"})

# ===== КАМПАНИИ =====
@app.get("/campaigns", response_class=HTMLResponse)
async def campaigns_page(request: Request):
    async with db.aiosqlite.connect(db.DB_PATH) as conn:
        cur = await conn.execute("SELECT * FROM campaigns")
        campaigns = await cur.fetchall()
    return templates.TemplateResponse(request, "campaigns.html", {"campaigns": campaigns})

@app.post("/campaigns/create")
async def create_campaign(name: str = Form(...), handler: str = Form(...), account_ids: str = Form(...), template_ids: str = Form(...)):
    await db.save_campaign(name, handler, account_ids, template_ids)
    return RedirectResponse("/campaigns?success=Кампания создана", status_code=303)

@app.post("/campaigns/{campaign_id}/start")
async def start_campaign(campaign_id: int):
    global campaigns_active
    if campaigns_active.get(campaign_id):
        return RedirectResponse("/campaigns?warning=Кампания уже запущена", status_code=303)
    campaigns_active[campaign_id] = True
    import sender as s
    await db.set_campaign_status(campaign_id, "active")
    asyncio.create_task(_campaign_wrapper(s, campaign_id))
    return RedirectResponse("/campaigns?success=Кампания запущена", status_code=303)

async def _campaign_wrapper(s, campaign_id):
    global campaigns_active
    try:
        await s.send_campaign(campaign_id)
    except Exception as e:
        print(f"[app] кампания {campaign_id} упала: {e}")
    finally:
        campaigns_active[campaign_id] = False
        await db.set_campaign_status(campaign_id, "paused")

@app.post("/campaigns/{campaign_id}/stop")
async def stop_campaign(campaign_id: int):
    await db.set_campaign_status(campaign_id, "paused")
    campaigns_active[campaign_id] = False
    return RedirectResponse("/campaigns?success=Кампания остановлена", status_code=303)

# ===== ШАБЛОНЫ =====
@app.get("/templates", response_class=HTMLResponse)
async def templates_page(request: Request):
    tmpls = await db.get_templates(active_only=False)
    return templates.TemplateResponse(request, "templates.html", {"templates": tmpls})

@app.post("/templates/add")
async def add_template(text: str = Form(...)):
    await db.save_template(text)
    return RedirectResponse("/templates?success=Шаблон добавлен", status_code=303)

# ===== ВХОДЯЩИЕ =====
@app.get("/incoming", response_class=HTMLResponse)
async def incoming_page(request: Request):
    inc = await db.get_incoming()
    return templates.TemplateResponse(request, "incoming.html", {"incoming": inc})

# ===== ЛОГИ =====
@app.get("/logs", response_class=HTMLResponse)
async def logs_page(request: Request):
    logs = await db.get_logs()
    return templates.TemplateResponse(request, "logs.html", {"logs": logs})

# ===== ПРОГРЕВ =====
@app.get("/warmup", response_class=HTMLResponse)
async def warmup_page(request: Request):
    async with db.aiosqlite.connect(db.DB_PATH) as conn:
        cur = await conn.execute("""
            SELECT a.id, a.phone, a.session_file, a.status,
                   COALESCE(w.day, 1) as day,
                   COALESCE(w.actions_today, 0) as actions,
                   COALESCE(w.status, 'cold') as warm_status,
                   w.last_action_at,
                   w.last_full_warmup_date
            FROM accounts a
            LEFT JOIN warmup w ON a.id = w.account_id
        """)
        rows = await cur.fetchall()

    warmups = []
    now = datetime.now()
    for row in rows:
        acc_id, phone, session_file, status, day, actions, warm_status, last_action, last_full = row
        cooldown_until = None
        cooldown_text = "—"
        can_warmup = True
        if last_full:
            try:
                last_dt = datetime.fromisoformat(last_full)
                cooldown_until = last_dt + timedelta(hours=24)
                if now < cooldown_until:
                    delta = cooldown_until - now
                    hours = int(delta.total_seconds() // 3600)
                    minutes = int((delta.total_seconds() % 3600) // 60)
                    cooldown_text = f"⏳ {hours}ч {minutes}м"
                    can_warmup = False
                else:
                    cooldown_text = "✅ Готов"
            except:
                cooldown_text = "—"
        warmups.append({
            "id": acc_id, "phone": phone, "session_file": session_file, "status": status,
            "day": day, "actions": actions, "warm_status": warm_status,
            "last_action": last_action, "last_full": last_full,
            "cooldown_until": cooldown_until, "cooldown_text": cooldown_text, "can_warmup": can_warmup,
        })
    return templates.TemplateResponse(request, "warmup.html", {"warmups": warmups})

@app.post("/warmup/{account_id}/run")
async def run_warmup(account_id: int):
    global warmup_active
    if warmup_active.get(account_id):
        return RedirectResponse("/warmup?warning=Прогрев уже идёт", status_code=303)
    warmup_active[account_id] = True
    import warmup as w
    asyncio.create_task(_warmup_wrapper(w, account_id))
    return RedirectResponse("/warmup?success=Прогрев запущен", status_code=303)

async def _warmup_wrapper(w, account_id):
    global warmup_active
    try:
        await w.warmup_account(account_id)
    except Exception as e:
        print(f"[app] прогрев {account_id} упал: {e}")
    finally:
        warmup_active[account_id] = False

@app.post("/warmup/run-all")
async def run_warmup_all():
    import warmup as w
    asyncio.create_task(w.warmup_all())
    return RedirectResponse("/warmup?success=Прогрев запущен", status_code=303)

@app.get("/warmup/logs", response_class=HTMLResponse)
async def warmup_logs_page(request: Request, account_id: int = None):
    logs = await db.get_warmup_logs(account_id=account_id, limit=1000)
    accounts = await db.get_all_accounts()
    return templates.TemplateResponse(request, "warmup_logs.html", {
        "logs": logs, "accounts": accounts, "selected_account": account_id
    })

# ===== НАСТРОЙКИ =====
@app.get("/settings", response_class=HTMLResponse)
async def settings_page(request: Request):
    settings = await db.get_all_settings()
    from config import DEFAULT_SETTINGS
    for k, v in DEFAULT_SETTINGS.items():
        settings.setdefault(k, v)
    return templates.TemplateResponse(request, "settings.html", {"settings": settings})

@app.post("/settings/save")
async def save_settings(
    api_id: str = Form(...),
    api_hash: str = Form(...),
    handler_username: str = Form(...),
    delay_min: str = Form(...),
    delay_max: str = Form(...),
    groq_api_key: str = Form(""),
    groq_proxy_url: str = Form(""),
    target_chats: str = Form(...),
    search_keywords: str = Form(...)
):
    await db.set_setting("api_id", api_id)
    await db.set_setting("api_hash", api_hash)
    await db.set_setting("handler_username", handler_username)
    await db.set_setting("delay_min", delay_min)
    await db.set_setting("delay_max", delay_max)
    await db.set_setting("groq_api_key", groq_api_key)
    await db.set_setting("groq_proxy_url", groq_proxy_url)
    await db.set_setting("target_chats", target_chats)
    await db.set_setting("search_keywords", search_keywords)
    return RedirectResponse("/settings?success=Настройки сохранены", status_code=303)