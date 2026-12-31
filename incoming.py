from telethon import TelegramClient, events
import database as db

async def listen_handler(session_file, campaign_id=None):
    cfg = await db.get_all_settings()
    api_id = int(cfg["api_id"])
    api_hash = cfg["api_hash"]

    if not session_file.startswith("sessions/"):
        session_file = f"sessions/{session_file}"

    from core import proxies as _proxies
    try:
        _kw = await _proxies.client_kwargs_for_session(session_file)
    except _proxies.ProxyRequiredError as e:
        print(f"[incoming] {e}")
        return
    client = TelegramClient(session_file, api_id, api_hash, **_kw)
    await client.start()

    @client.on(events.NewMessage(incoming=True))
    async def handler(event):
        sender = await event.get_sender()
        if sender.bot:
            return
        await db.save_incoming(
            user_id=sender.id,
            username=sender.username or "",
            message=event.message.text or "",
            campaign_id=campaign_id
        )

    print("[incoming] слушаю обработчик...")
    await client.run_until_disconnected()