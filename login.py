import asyncio
import sys
from telethon import TelegramClient
import database as db

async def main():
    if len(sys.argv) < 2:
        print("Использование: python login.py sessions/acc1")
        return

    session_name = sys.argv[1]
    cfg = await db.get_all_settings()

    api_id = cfg.get("api_id")
    api_hash = cfg.get("api_hash")

    if not api_id or not api_hash or api_id == "1234567":
        print("ОШИБКА: API_ID/API_HASH не настроены.")
        print("Зайди в панель /settings и введи реальные значения с my.telegram.org")
        return

    print(f"[login] Сессия: {session_name}")
    print(f"[login] API_ID: {api_id}")
    print(f"[login] Запускаю вход в Telegram...")

    from core import proxies as _proxies
    try:
        _kw = await _proxies.client_kwargs_for_session(session_name)
    except _proxies.ProxyRequiredError as e:
        print(f"ОШИБКА: {e}")
        return
    client = TelegramClient(session_name, int(api_id), api_hash, **_kw)
    await client.start()

    me = await client.get_me()
    username = f"@{me.username}" if me.username else "(без username)"
    print(f"[login] УСПЕХ: {me.first_name} {me.last_name or ''} {username}")
    print(f"[login] ID: {me.id}")
    print(f"[login] Файл сессии: {session_name}.session")

    await client.disconnect()

if __name__ == "__main__":
    asyncio.run(main())