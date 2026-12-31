import asyncio
import random
from telethon import TelegramClient
import database as db
from core.paths import resolve_session_path
from core.translit import apply_bypass as _apply_bypass
from core.translit import translit as _translit_text

DAY_LIMITS = {
    1: 3, 2: 5, 3: 8, 4: 12, 5: 18, 6: 25, 7: 30,
}

async def send_campaign(campaign_id):
    cfg = await db.get_all_settings()
    api_id = int(cfg["api_id"])
    api_hash = cfg["api_hash"]
    delay_min = int(cfg["delay_min"])
    delay_max = int(cfg["delay_max"])

    campaign = await db.get_campaign(campaign_id)
    if not campaign:
        print("[sender] кампания не найдена")
        return

    handler = campaign[2]
    bypass_mode = int(campaign[7]) if len(campaign) > 7 and campaign[7] is not None else 0
    templates = await db.get_templates()
    if campaign[4]:
        wanted = {int(x) for x in str(campaign[4]).split(",") if x.strip().isdigit()}
        templates = [t for t in templates if t[0] in wanted] or templates
    if not templates:
        templates = [(None, "🎁 За подарком: {handler}", 1)]

    allowed_accs = None
    dead_accs = set()  # сессии, признанные неавторизованными в этом запуске
    if campaign[3]:
        allowed_accs = {int(x) for x in str(campaign[3]).split(",") if x.strip().isdigit()}

    users = await db.get_unsent_users(limit=500)
    client = None
    current_acc = None
    idle_rounds = 0

    for user in users:
        # Уважаем паузу из панели/exe (статус кампании может меняться на ходу)
        current = await db.get_campaign(campaign_id)
        if current and current[5] == "paused":
            print("[sender] кампания на паузе — остановка цикла отправки")
            break
        # Берём активный аккаунт без спам-блока (с учётом списка кампании)
        accs = await db.get_active_accounts()
        if allowed_accs is not None:
            accs = [a for a in accs if a[0] in allowed_accs]
        accs = [a for a in accs if a[0] not in dead_accs]
        if not accs:
            idle_rounds += 1
            print("[sender] нет доступных аккаунтов без спам-блока")
            if idle_rounds >= 3:
                print("[sender] остановка кампании: нет свободных аккаунтов")
                break
            await asyncio.sleep(60)
            continue
        idle_rounds = 0

        acc = accs[0]

        # Проверка прогрева
        warm = await db.get_warmup(acc[0])
        if warm:
            day = warm[2]
            limit = DAY_LIMITS.get(day, 3)
            if acc[4] >= limit:
                print(f"[sender] аккаунт {acc[0]} (день {day}) исчерпал лимит {limit}")
                await asyncio.sleep(60)
                continue

        session_path = resolve_session_path(acc[2])

        if not client or current_acc != acc[0]:
            if client:
                await client.disconnect()
            from core import proxies as _proxies
            try:
                _kw = await _proxies.client_kwargs_for_account(acc[0])
            except _proxies.ProxyRequiredError as e:
                print(f"[sender] аккаунт {acc[0]}: {e}")
                dead_accs.add(acc[0])
                continue
            client = TelegramClient(session_path, api_id, api_hash, **_kw)
            try:
                await asyncio.wait_for(client.connect(), timeout=30)
            except Exception as e:
                print(f"[sender] аккаунт {acc[0]}: не подключился ({e}) — пропускаю")
                try:
                    await client.disconnect()
                except Exception:
                    pass
                client = None
                dead_accs.add(acc[0])
                continue
            if not await client.is_user_authorized():
                print(f"[sender] аккаунт {acc[0]}: сессия не авторизована, пропускаю")
                await client.disconnect()
                client = None
                dead_accs.add(acc[0])
                continue
            current_acc = acc[0]

        text = random.choice(templates)[1].replace("{handler}", handler)
        text = _apply_bypass(text, bypass_mode)

        try:
            await client.send_message(user[2], text)
            await db.mark_sent(user[1])
            await db.inc_sent_today(acc[0])
            await db.log_send(acc[0], user[1], text, "ok")
            print(f"[sender] @{user[2]}: ok (акк {acc[0]})")
        except Exception as e:
            await db.log_send(acc[0], user[1], text, "error", str(e))
            print(f"[sender] @{user[2]}: {e}")

        await asyncio.sleep(random.randint(delay_min, delay_max))

    if client:
        await client.disconnect()

async def test_send(account_id, target, text, translit_flag=0):
    """Send one text to a test recipient (e.g. owner's own account) via a chosen account."""
    cfg = await db.get_all_settings()
    api_id = int(cfg["api_id"])
    api_hash = cfg["api_hash"]
    acc = await db.get_account_by_id(int(account_id))
    if not acc:
        return {"ok": False, "error": "Аккаунт-отправитель не найден"}
    text = _apply_bypass(text, int(translit_flag or 0))
    from core import proxies as _proxies
    try:
        _kw = await _proxies.client_kwargs_for_account(acc[0])
    except _proxies.ProxyRequiredError as e:
        return {"ok": False, "error": str(e)}
    client = TelegramClient(resolve_session_path(acc[2]), api_id, api_hash, **_kw)
    try:
        await asyncio.wait_for(client.connect(), timeout=30)
        if not await client.is_user_authorized():
            return {"ok": False, "error": "Сессия аккаунта-отправителя не авторизована"}
        await client.send_message(target, text)
    except Exception as e:
        return {"ok": False, "error": f"Не отправилось: {str(e)[:250]}"}
    finally:
        try:
            await client.disconnect()
        except Exception:
            pass
    await db.log_send(acc[0], str(target), text, "ok")
    return {"ok": True, "reply": f"✅ Тест отправлен с аккаунта #{acc[0]} на {target} — проверь, что дошло"}
