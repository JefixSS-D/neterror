import asyncio
from telethon import TelegramClient, functions
import database as db
from core.paths import resolve_session_path

async def get_cfg():
    return await db.get_all_settings()

async def parse_chat_members(client, chat_username):
    """Парсит участников чата. Отмечает чат как спарсенный по его ID."""
    try:
        chat = await client.get_entity(chat_username)
        count = 0
        async for user in client.iter_participants(chat):
            if user.bot or user.deleted:
                continue
            if not user.username:
                continue
            await db.save_user(
                user_id=user.id,
                username=user.username,
                first_name=user.first_name or "",
                last_name=user.last_name or "",
                source_chat=chat_username
            )
            count += 1
        await db.mark_chat_parsed(chat.id)
        return count
    except Exception as e:
        print(f"[parser] {chat_username}: {e}")
        return 0

async def search_chats(client, keyword):
    try:
        result = await client(functions.contacts.SearchRequest(q=keyword, limit=50))
        for chat in result.chats:
            await db.save_chat(
                chat_id=chat.id,
                title=getattr(chat, 'title', ''),
                username=getattr(chat, 'username', None),
                type_=type(chat).__name__,
                members=getattr(chat, 'participants_count', 0) or 0
            )
    except Exception as e:
        print(f"[search] {keyword}: {e}")

async def parse_all():
    cfg = await get_cfg()
    api_id = int(cfg["api_id"])
    api_hash = cfg["api_hash"]
    chats = [c.strip() for c in cfg["target_chats"].split("\n") if c.strip()]
    keywords = [k.strip() for k in cfg["search_keywords"].split("\n") if k.strip()]

    acc = await db.get_active_account()
    if not acc:
        print("[parser] нет активных аккаунтов в БД")
        return

    session_path = resolve_session_path(acc[2])

    print(f"[parser] использую сессию: {session_path}")
    from core import proxies as _proxies
    try:
        _kw = await _proxies.client_kwargs_for_account(acc[0])
    except _proxies.ProxyRequiredError as e:
        print(f"[parser] {e}")
        return
    client = TelegramClient(session_path, api_id, api_hash, **_kw)
    await client.connect()
    if not await client.is_user_authorized():
        print("[parser] сессия не авторизована — перевойди в аккаунт по QR")
        await client.disconnect()
        return

    for chat_username in chats:
        chat = None
        try:
            chat = await client.get_entity(chat_username)
        except Exception as e:
            print(f"[parser] не смог получить чат {chat_username}: {e}")
            continue

        # Проверяем, не спарсен ли уже
        async with db.aiosqlite.connect(db.DB_PATH) as conn:
            cur = await conn.execute("SELECT parsed FROM chats WHERE chat_id=?", (str(chat.id),))
            row = await cur.fetchone()

        # Сохраняем/обновляем инфу о чате
        await db.save_chat(
            chat_id=chat.id,
            title=getattr(chat, 'title', chat_username),
            username=getattr(chat, 'username', None),
            type_=type(chat).__name__,
            members=getattr(chat, 'participants_count', 0) or 0
        )

        if row and row[0]:
            print(f"[parser] {chat_username}: уже спарсен, пропуск")
            continue

        n = await parse_chat_members(client, chat_username)
        print(f"[parser] {chat_username}: {n}")

    # Автопоиск новых чатов по ключам
    for kw in keywords:
        await search_chats(client, kw)

    await client.disconnect()