import asyncio
import re
from datetime import datetime, timedelta
from telethon import TelegramClient, events
import database as db

SPAMBOT = "SpamBot"


async def check_spam(account_id):
    """Проверяет аккаунт на спам-блок через @SpamBot"""
    async with db.aiosqlite.connect(db.DB_PATH) as conn:
        cur = await conn.execute("SELECT * FROM accounts WHERE id=?", (account_id,))
        acc = await cur.fetchone()

    if not acc:
        print(f"[spam] аккаунт {account_id} не найден")
        return

    cfg = await db.get_all_settings()
    api_id = int(cfg["api_id"])
    api_hash = cfg["api_hash"]

    session_path = acc[2]
    if not session_path.startswith("sessions/"):
        session_path = f"sessions/{session_path}"

    client = TelegramClient(session_path, api_id, api_hash)
    await client.start()

    try:
        # Отправляем /start боту
        await client.send_message(SPAMBOT, "/start")
        await asyncio.sleep(4)

        # Читаем последнее сообщение от бота
        messages = await client.get_messages(SPAMBOT, limit=1)
        if not messages:
            print(f"[spam] @SpamBot не ответил на аккаунте {account_id}")
            await db.set_spam_status(account_id, "unknown")
            return

        reply = messages[0].text or ""
        print(f"[spam] аккаунт {account_id}: {reply[:200]}")

        reply_lower = reply.lower()

        # ===== ЧИСТ =====
        if ("свободен" in reply_lower or "нет ограничений" in reply_lower or
            "good news" in reply_lower or "no limits" in reply_lower or
            "no restrictions" in reply_lower or "free" in reply_lower):
            await db.set_spam_status(account_id, "clean")
            print(f"[spam] аккаунт {account_id}: ЧИСТ ✅")

        # ===== ВРЕМЕННЫЙ БЛОК =====
        elif ("временно ограничен" in reply_lower or
              "temporarily limited" in reply_lower or
              "к сожалению" in reply_lower or
              "ограничен" in reply_lower):

            match = re.search(r'(\d{1,2})\s+(\w+)\s+(\d{4})', reply)
            if match:
                day, month_str, year = match.groups()
                months_ru = {
                    "янв": 1, "фев": 2, "мар": 3, "апр": 4,
                    "ма": 5, "мая": 5, "июн": 6, "июл": 7,
                    "авг": 8, "сен": 9, "окт": 10, "ноя": 11, "дек": 12,
                }
                months_en = {
                    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
                    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
                }
                month_key = month_str.lower()[:3]
                month = months_ru.get(month_key) or months_en.get(month_key) or 1
                block_until = f"{year}-{month:02d}-{int(day):02d}"
                await db.set_spam_status(account_id, "limited", block_until)
                print(f"[spam] аккаунт {account_id}: БЛОК до {block_until}")
            else:
                await db.set_spam_status(account_id, "limited")
                print(f"[spam] аккаунт {account_id}: БЛОК (дата не распознана)")

        # ===== ПОСТОЯННЫЙ БЛОК =====
        elif ("permanent" in reply_lower or
              "навсегда" in reply_lower or
              "permanently" in reply_lower or
              "заблокирован" in reply_lower):
            await db.set_spam_status(account_id, "banned")
            print(f"[spam] аккаунт {account_id}: ПОСТОЯННЫЙ БЛОК ⛔")

        else:
            await db.set_spam_status(account_id, "unknown")
            print(f"[spam] аккаунт {account_id}: статус неизвестен")

    except Exception as e:
        print(f"[spam] ошибка аккаунта {account_id}: {e}")
        await db.set_spam_status(account_id, "error")

    finally:
        try:
            await client.disconnect()
        except:
            pass


async def check_all_spam():
    """Проверяет все активные аккаунты"""
    async with db.aiosqlite.connect(db.DB_PATH) as conn:
        cur = await conn.execute("SELECT id FROM accounts WHERE status='active'")
        accounts = await cur.fetchall()

    for (acc_id,) in accounts:
        try:
            await check_spam(acc_id)
        except Exception as e:
            print(f"[spam] аккаунт {acc_id}: {e}")
        await asyncio.sleep(10)