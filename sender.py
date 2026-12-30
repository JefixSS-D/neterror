import asyncio
import random
from telethon import TelegramClient
import database as db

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
    templates = await db.get_templates()
    if not templates:
        templates = [(None, "🎁 За подарком: {handler}", 1)]

    users = await db.get_unsent_users(limit=500)
    client = None
    current_acc = None

    for user in users:
        # Берём первый активный аккаунт без спам-блока
        accs = await db.get_active_accounts()
        if not accs:
            print("[sender] нет активных аккаунтов без спам-блока")
            await asyncio.sleep(60)
            continue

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

        session_path = acc[2]
        if not session_path.startswith("sessions/"):
            session_path = f"sessions/{session_path}"

        if not client or current_acc != acc[0]:
            if client:
                await client.disconnect()
            client = TelegramClient(session_path, api_id, api_hash)
            await client.start()
            current_acc = acc[0]

        text = random.choice(templates)[1].replace("{handler}", handler)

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