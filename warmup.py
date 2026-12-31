import asyncio
import random
import os
from pathlib import Path
import httpx
import json
from datetime import datetime, date, timedelta
from telethon import TelegramClient, functions
from telethon.tl.functions.channels import JoinChannelRequest, GetParticipantRequest
from telethon.tl.functions.messages import GetMessagesViewsRequest, SendReactionRequest
from telethon.tl.functions.users import GetFullUserRequest
from telethon.tl.functions.account import (
    UpdateProfileRequest,
    UpdateBirthdayRequest,
    SetPrivacyRequest,
    UpdateUsernameRequest,
    UpdateStatusRequest,
)
from telethon.tl.functions.photos import UploadProfilePhotoRequest
from telethon.tl.types import (
    Birthday,
    ReactionEmoji,
    InputPrivacyKeyPhoneNumber,
    InputPrivacyKeyStatusTimestamp,
    InputPrivacyKeyForwards,
    InputPrivacyKeyPhoneCall,
    InputPrivacyValueDisallowAll,
)
from telethon.errors import UserNotParticipantError, FloodWaitError, ChatWriteForbiddenError
import database as db
from core.paths import DATA_DIR, MEDIA_DIR, resolve_session_path

# ===== СПИСКИ ДЛЯ ПРОГРЕВА =====

# Публичные каналы (рандомные из большого списка)
ALL_CHANNELS = [
    "durov", "telegram", "tgstat", "tginfo",
    "mir_supercell", "easyapk", "pekagame", "br_dev",
    "silero_voice_news", "vanileaks", "mlbbcis", "dnclserv",
    "playerok_com", "dreamtikva", "csgomajor", "holdiktele",
    "alexey070315", "androeed_games", "kupikod_gold",
    "wutheringwaves_ru", "nulls_brawl", "grandroleplay",
    "androido_aifon", "mlbb_rofls", "tproger", "breakingmash",
    "rbc_news", "mk_news", "rian_ru", "medvedev_telegram",
    "rybar", "davydovin", "mosguru", "mskint",
]

# Публичные чаты (для вступления)
ALL_CHATS = [
    "chat_minsk", "chat_rb", "baraholka_by_chat",
    "minsk_chat", "belarus_chat", "chat_brest",
    "chat_gomel", "chat_vitebsk", "chat_grodno",
]

# Реакции (эмодзи)
REACTIONS = ["👍", "❤️", "🔥", "😍", "🤩", "🎉", "👏", "💯"]

# Тексты для «Избранного»
SAVED_TEXTS = [
    "тест", "заметка", "не забыть", "купить", "позвонить",
    "список дел", "идея", "потом", "важное", "проверить",
]

# Тексты для чатов
CHAT_TEXTS = ["+", "привет", "как дела?", "что нового?", "интересно", "спасибо", "ок", "да", "нет", "норм"]

# ===== ПУЛЫ ДАННЫХ =====

FIRST_NAMES = [
    "Александр", "Дмитрий", "Максим", "Сергей", "Андрей",
    "Алексей", "Артём", "Илья", "Кирилл", "Михаил",
    "Никита", "Матвей", "Роман", "Егор", "Арсений",
    "Иван", "Денис", "Евгений", "Даниил", "Тимофей",
    "Владислав", "Игорь", "Олег", "Юрий", "Антон",
    "Николай", "Глеб", "Степан", "Лев", "Марк",
    "Пётр", "Вадим", "Борис", "Григорий", "Фёдор",
    "Анатолий", "Вячеслав", "Константин", "Валентин", "Эдуард",
    "Анна", "Мария", "Екатерина", "Ольга", "Наталья",
    "Елена", "Ирина", "Татьяна", "Светлана", "Юлия",
    "Ксения", "Виктория", "Дарья", "Полина", "Алиса",
    "София", "Милана", "Валерия", "Вероника", "Кристина",
    "Арина", "Диана", "Ева", "Марина", "Надежда",
]

LAST_NAMES = [
    "Иванов", "Смирнов", "Кузнецов", "Попов", "Васильев",
    "Петров", "Соколов", "Михайлов", "Новиков", "Фёдоров",
    "Морозов", "Волков", "Алексеев", "Лебедев", "Семёнов",
    "Егоров", "Павлов", "Козлов", "Степанов", "Николаев",
    "Орлов", "Андреев", "Макаров", "Никитин", "Захаров",
    "Зайцев", "Соловьёв", "Борисов", "Яковлев", "Григорьев",
]

BIOS = [
    "Люблю музыку и спорт 🎵", "Просто живу 🖤", "Минск 📍",
    "В поиске себя", "Учусь, работаю, отдыхаю", "Всё будет хорошо ✨",
    "Не пишу первым", "Спорт, книги, кино", "🌙", "Люблю путешествия ✈️",
    "Кофе и книги ☕", "Живу здесь и сейчас", "Мечтаю о море 🌊",
    "Мемы и музыка", "Просто ❤️", "Спокойствие и тишина",
]

AVATARS = [f"https://i.pravatar.cc/500?img={i}" for i in range(1, 71)]

# ===== ТРАНСЛИТ =====
TRANSLIT = {
    'а':'a','б':'b','в':'v','г':'g','д':'d','е':'e','ё':'e','ж':'zh','з':'z',
    'и':'i','й':'y','к':'k','л':'l','м':'m','н':'n','о':'o','п':'p','р':'r',
    'с':'s','т':'t','у':'u','ф':'f','х':'h','ц':'ts','ч':'ch','ш':'sh','щ':'sch',
    'ъ':'','ы':'y','ь':'','э':'e','ю':'yu','я':'ya',
}

def translit(text):
    result = ""
    for ch in text.lower():
        result += TRANSLIT.get(ch, ch)
    return result


# ===== ПЛАНЫ ПО ДНЯМ =====

DAY_PLANS = {
    1: {
        "name": "Знакомство",
        "actions": ["profile", "subscribe_random"],
        "limit": 5,
    },
    2: {
        "name": "Расширение",
        "actions": ["subscribe_random", "read", "react"],
        "limit": 8,
    },
    3: {
        "name": "Социализация",
        "actions": ["join_chat", "read", "react", "view_profile"],
        "limit": 12,
    },
    4: {
        "name": "Активность",
        "actions": ["saved_msg", "react", "view_profile", "read"],
        "limit": 18,
    },
    5: {
        "name": "Лёгкий диалог",
        "actions": ["chat_msg", "subscribe_random", "react", "read"],
        "limit": 25,
    },
    6: {
        "name": "Подготовка",
        "actions": ["saved_msg", "chat_msg", "view_profile", "react"],
        "limit": 30,
    },
    7: {
        "name": "Готов",
        "actions": [],
        "limit": 30,
    },
}


# ===== ФУНКЦИИ ДЕЙСТВИЙ =====

_DEAD_ENTITY_MARKERS = ("nobody is using this username", "username is unacceptable",
                        "cannot find any entity", "no user has this username",
                        "username invalid", "channel invalid", "chat id invalid")


def _dead_entity(e) -> bool:
    """True when a warmup target chat/channel simply doesn't exist any more.
    Public lists rotate — those are expected, so they log as skip, not error."""
    msg = str(e or "").lower()
    if any(m in msg for m in _DEAD_ENTITY_MARKERS):
        return True
    try:
        from telethon.errors import UsernameInvalidError, UsernameNotOccupiedError, UserNotFoundError
        return isinstance(e, (UsernameInvalidError, UsernameNotOccupiedError, UserNotFoundError))
    except Exception:
        return False


async def action_subscribe_random(client, account_id):
    """Подписка на случайный канал с проверкой"""
    ch = random.choice(ALL_CHANNELS)
    try:
        entity = await client.get_entity(ch)
        await client(JoinChannelRequest(entity))
        await asyncio.sleep(3)
        try:
            await client(GetParticipantRequest(channel=entity, participant="me"))
            await db.log_warmup(account_id, "subscribe", f"@{ch}", "ok")
            await screen_open_chat(client, account_id, entity)
            print(f"[warmup] подписка @{ch} ✅")
            return True
        except UserNotParticipantError:
            await db.log_warmup(account_id, "subscribe", f"@{ch}", "error", "не участник")
            return False
    except FloodWaitError as e:
        await db.log_warmup(account_id, "subscribe", f"@{ch}", "error", f"FloodWait {e.seconds}s")
        await screen_wait(account_id, e.seconds)
        return False
    except Exception as e:
        if _dead_entity(e):
            await db.log_warmup(account_id, "subscribe", f"@{ch}", "skip", "канал не найден (мёртвый из списка)")
            await screen_error(account_id, "Канал не найден")
        else:
            await db.log_warmup(account_id, "subscribe", f"@{ch}", "error", str(e))
        return False


async def action_join_chat(client, account_id):
    """Вступление в случайный чат"""
    chat = random.choice(ALL_CHATS)
    try:
        entity = await client.get_entity(chat)
        await client(JoinChannelRequest(entity))
        await db.log_warmup(account_id, "join_chat", f"@{chat}", "ok")
        await screen_open_chat(client, account_id, entity)
        print(f"[warmup] чат @{chat} ✅")
        return True
    except Exception as e:
        if _dead_entity(e):
            await db.log_warmup(account_id, "join_chat", f"@{chat}", "skip", "чат не найден (мёртвый из списка)")
            await screen_error(account_id, "Чат не найден")
        else:
            await db.log_warmup(account_id, "join_chat", f"@{chat}", "error", str(e))
        return False


async def action_read(client, account_id):
    """Real reading: fetch posts, bump view counters, mark as read."""
    ch = random.choice(ALL_CHANNELS)
    try:
        entity = await client.get_entity(ch)
        msgs = []
        async for msg in client.iter_messages(entity, limit=5):
            msgs.append(msg)
        if msgs:
            try:
                await client(GetMessagesViewsRequest(
                    peer=entity, id=[m.id for m in msgs], increment=True))
            except Exception:
                pass
            try:
                await client.send_read_acknowledge(entity, msgs[0].id)
            except Exception:
                pass
        await screen_open_chat(client, account_id, entity, phase="reading", msgs=msgs)
        await db.log_warmup(account_id, "read", f"@{ch}", "ok")
        return True
    except Exception as e:
        if _dead_entity(e):
            await db.log_warmup(account_id, "read", f"@{ch}", "skip", "канал не найден (мёртвый из списка)")
            await screen_error(account_id, "Канал не найден")
        else:
            await db.log_warmup(account_id, "read", f"@{ch}", "error", str(e))
        return False


async def action_react(client, account_id):
    """Реакция на случайный пост. Каналы часто разрешают лишь часть эмодзи —
    пробуем выбранную, потом универсальные 👍/❤️/🔥; если каналу реакции
    недоступны вовсе, пишем skip, а не error."""
    ch = random.choice(ALL_CHANNELS)
    try:
        entity = await client.get_entity(ch)
        await screen_open_chat(client, account_id, entity)
        async for msg in client.iter_messages(entity, limit=5):
            if msg.id:
                candidates = [random.choice(REACTIONS), "👍", "❤️", "🔥"]
                seen = set()
                last_err = None
                for emoji in candidates:
                    if emoji in seen:
                        continue
                    seen.add(emoji)
                    try:
                        await client(SendReactionRequest(
                            peer=entity, msg_id=msg.id,
                            reaction=[ReactionEmoji(emoticon=emoji)]))
                        await db.log_warmup(account_id, "react", f"@{ch}", "ok")
                        await screen_reaction(account_id, msg.id, emoji)
                        print(f"[warmup] реакция {emoji} в @{ch}")
                        return True
                    except Exception as e:
                        last_err = e
                await db.log_warmup(account_id, "react", f"@{ch}", "skip",
                                    str(last_err)[:120] if last_err else "reactions unavailable")
                return False
        return False
    except Exception as e:
        if _dead_entity(e):
            await db.log_warmup(account_id, "react", f"@{ch}", "skip", "канал не найден (мёртвый из списка)")
            await screen_error(account_id, "Канал не найден")
        else:
            await db.log_warmup(account_id, "react", f"@{ch}", "error", str(e))
        return False


async def action_view_profile(client, account_id):
    """Просмотр профиля случайного юзера из чатов"""
    chat = random.choice(ALL_CHATS)
    try:
        entity = await client.get_entity(chat)
        await screen_open_chat(client, account_id, entity)
        users = []
        async for user in client.iter_participants(entity, limit=20):
            if user.username and not user.bot:
                users.append(user)
        if not users:
            return False
        target = random.choice(users)
        await client(GetFullUserRequest(target))
        await screen_set(account_id, phase="profile", profile={
            "id": int(getattr(target, "id", 0) or 0), "name": _entity_title(target),
            "username": f"@{target.username}" if getattr(target, "username", None) else "",
            "photo": await _avatar_file(client, target)})
        await db.log_warmup(account_id, "view_profile", f"@{target.username}", "ok")
        print(f"[warmup] профиль @{target.username}")
        return True
    except Exception as e:
        if _dead_entity(e):
            await db.log_warmup(account_id, "view_profile", "—", "skip", "чат не найден (мёртвый из списка)")
            await screen_error(account_id, "Чат не найден")
        else:
            await db.log_warmup(account_id, "view_profile", "—", "error", str(e))
        return False


async def action_saved_msg(client, account_id, texts=None):
    """Сообщение в «Избранное» (ИИ-тексты, если собраны; иначе шаблоны)"""
    try:
        text = random.choice(texts) if texts else random.choice(SAVED_TEXTS)
        try:
            _me = await client.get_entity("me")
        except Exception:
            _me = None
        if _me is not None:
            await screen_open_chat(client, account_id, _me, title_override="Избранное")
        await screen_typing(account_id, text)
        await asyncio.sleep(1.5)
        _sent = await client.send_message("me", text)
        await screen_sent(account_id, getattr(_sent, "id", 0), text)
        await db.log_warmup(account_id, "saved_msg", "me", "ok")
        print(f"[warmup] избранное: {text}")
        return True
    except Exception as e:
        await db.log_warmup(account_id, "saved_msg", "me", "error", str(e))
        return False


async def action_chat_msg(client, account_id, texts=None):
    """Message in a random group chat, with typing simulation before sending."""
    chat = random.choice(ALL_CHATS)
    try:
        entity = await client.get_entity(chat)
        await screen_open_chat(client, account_id, entity)
        text = random.choice(texts) if texts else random.choice(CHAT_TEXTS)
        await screen_typing(account_id, text)
        try:
            async with client.action(entity, "typing"):
                await asyncio.sleep(random.randint(2, 5))
        except Exception:
            pass
        _sent = await client.send_message(entity, text)
        await screen_sent(account_id, getattr(_sent, "id", 0), text)
        await db.log_warmup(account_id, "chat_msg", f"@{chat}", "ok")
        print(f"[warmup] сообщение в @{chat}: {text}")
        return True
    except ChatWriteForbiddenError:
        await db.log_warmup(account_id, "chat_msg", f"@{chat}", "skip", "нет прав писать — только чтение")
        await screen_error(account_id, "Нет прав писать в этот чат")
        return False
    except Exception as e:
        if _dead_entity(e):
            await db.log_warmup(account_id, "chat_msg", f"@{chat}", "skip", "чат не найден (мёртвый из списка)")
            await screen_error(account_id, "Чат не найден")
        else:
            await db.log_warmup(account_id, "chat_msg", f"@{chat}", "error", str(e))
        return False


# ===== УЛУЧШЕНИЯ ПРОГРЕВА (присутствие, диалоги, ИИ-тексты) =====

_WARMUP_RUNNING: set = set()
_WARMUP_PAUSED: set = set()
_WARMUP_STOP: set = set()


def pause_warmup(account_id) -> bool:
    _WARMUP_PAUSED.add(int(account_id))
    return True


def resume_warmup(account_id) -> bool:
    _WARMUP_PAUSED.discard(int(account_id))
    return True


def stop_warmup(account_id) -> bool:
    _WARMUP_STOP.add(int(account_id))
    _WARMUP_PAUSED.discard(int(account_id))
    return True


async def _download_avatar(url: str, path: str):
    """Async avatar download (the old blocking urllib froze the server loop)."""
    async with httpx.AsyncClient(timeout=20, follow_redirects=True) as c:
        r = await c.get(url, headers={"User-Agent": "Mozilla/5.0"})
        r.raise_for_status()
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_bytes(r.content)


async def _ai_batch_texts(desc: str, fallback: list, count: int = 4) -> list:
    """Batch of natural warmup phrases from Cloudflare AI; templates on any failure."""
    try:
        from core.cloudflare_ai import ai_ready

        if await ai_ready():
            from core.ai_message import generate_variants

            variants = await asyncio.wait_for(
                generate_variants(desc, count=count,
                                  style="естественно и разговорно, по-русски", intensity=0.05),
                timeout=40,
            )
            clean = [str(v).strip() for v in (variants or []) if str(v).strip()]
            if clean:
                return clean
    except Exception:
        pass
    return list(fallback)


async def _ai_chat_texts():
    """Short natural group phrases: Cloudflare AI when configured, else templates."""
    return await _ai_batch_texts(
        "короткое нейтральное сообщение в обычный групповой чат: приветствие или живая реакция на общий разговор, без рекламы, ссылок и спама",
        CHAT_TEXTS, count=4)


async def _ai_saved_texts():
    """Заметки в «Избранное» от ИИ (раньше были только шаблонные) — живые, разные."""
    return await _ai_batch_texts(
        "короткая заметка самому себе в Избранное: мысль, план на день, список дел, идея или короткая цитата — без рекламы и ссылок",
        SAVED_TEXTS, count=5)


async def action_inter_account(client, account_id, api_id, api_hash, me=None):
    """Short DM exchange between two OWN accounts.

    Dialogues (both sides write + read receipts) are the strongest trust
    signal for later private outreach — channel reads/reactions alone
    barely affect DM limits. Uses another active account from the panel.
    """
    peer_client = None
    peer_phone = "—"
    try:
        async with db.aiosqlite.connect(db.DB_PATH) as conn:
            cur = await conn.execute(
                "SELECT id, session_file, phone FROM accounts WHERE id<>? AND status='active' LIMIT 5",
                (account_id,),
            )
            peers = await cur.fetchall()
        if not peers:
            return False
        peer_id, peer_session, peer_phone = random.choice(peers)
        from core import proxies as _proxies
        try:
            _peer_kw = await _proxies.client_kwargs_for_account(peer_id)
        except _proxies.ProxyRequiredError as e:
            await db.log_warmup(account_id, "inter_chat", f"@{peer_phone}", "skip", str(e)[:150])
            return False
        peer_client = TelegramClient(resolve_session_path(peer_session), api_id, api_hash, **_peer_kw)
        await asyncio.wait_for(peer_client.connect(), timeout=30)
        if not await peer_client.is_user_authorized():
            return False
        peer_me = await peer_client.get_me()
        if me is None:
            me = await client.get_me()
        texts = await _ai_chat_texts()
        t1 = random.choice(texts)
        t2 = random.choice([t for t in texts if t != t1] or texts)
        try:
            await screen_open_chat(client, account_id, peer_me)
        except Exception:
            pass
        try:
            await screen_open_chat(peer_client, peer_id, me)
        except Exception:
            pass
        await screen_typing(account_id, t1)
        try:
            async with client.action(peer_me, "typing"):
                await asyncio.sleep(random.randint(2, 5))
        except Exception:
            pass
        _s1 = await client.send_message(peer_me, t1)
        await screen_sent(account_id, getattr(_s1, "id", 0), t1)
        await asyncio.sleep(random.randint(5, 15))
        await screen_typing(peer_id, t2)
        try:
            async with peer_client.action(me, "typing"):
                await asyncio.sleep(random.randint(2, 5))
        except Exception:
            pass
        _s2 = await peer_client.send_message(me, t2)
        await screen_sent(peer_id, getattr(_s2, "id", 0), t2)
        await asyncio.sleep(random.randint(3, 8))
        try:
            await client.send_read_acknowledge(peer_me)
        except Exception:
            pass
        await db.log_warmup(account_id, "inter_chat", f"@{peer_phone}", "ok")
        print(f"[warmup] межаккаунтный диалог с {peer_phone}: ок")
        return True
    except Exception as e:
        await db.log_warmup(account_id, "inter_chat", f"@{peer_phone}", "error", str(e)[:200])
        return False
    finally:
        if peer_client is not None:
            try:
                await peer_client.disconnect()
            except Exception:
                pass


# ===== ПРОФИЛЬ =====

async def setup_profile(client, account_id):
    try:
        first = random.choice(FIRST_NAMES)
        last = random.choice(LAST_NAMES)
        bio = random.choice(BIOS)

        await client(UpdateProfileRequest(first_name=first, last_name=last, about=bio))
        await db.log_warmup(account_id, "profile_name", f"{first} {last}", "ok")
        await asyncio.sleep(random.randint(3, 8))

        # Username
        base = translit(first)
        for attempt in range(5):
            username = f"{base}{random.randint(100, 99999)}"
            try:
                await client(UpdateUsernameRequest(username=username))
                await db.log_warmup(account_id, "username", f"@{username}", "ok")
                break
            except Exception:
                await asyncio.sleep(2)

        await asyncio.sleep(random.randint(3, 8))

        # ДР
        try:
            year = random.randint(1985, 2004)
            month = random.randint(1, 12)
            day = random.randint(1, 28)
            await client(UpdateBirthdayRequest(
                birthday=Birthday(day=day, month=month, year=year)
            ))
            await db.log_warmup(account_id, "birthday", f"{day:02d}.{month:02d}.{year}", "ok")
        except Exception as e:
            await db.log_warmup(account_id, "birthday", "—", "error", str(e))

        await asyncio.sleep(random.randint(3, 8))

        # Аватарка (async download — blocking urllib froze the server loop)
        avatar_url = random.choice(AVATARS)
        avatar_path = str(Path(MEDIA_DIR) / f"avatar_{account_id}.jpg")
        try:
            await _download_avatar(avatar_url, avatar_path)
            await client(UploadProfilePhotoRequest(file=await client.upload_file(avatar_path)))
            await db.log_warmup(account_id, "profile_avatar", avatar_url, "ok")
        except Exception as e:
            await db.log_warmup(account_id, "profile_avatar", "—", "error", str(e))
        finally:
            try:
                os.remove(avatar_path)
            except Exception:
                pass

        await asyncio.sleep(random.randint(3, 8))

        # Приватность
        for name, key in [
            ("phone", InputPrivacyKeyPhoneNumber()),
            ("last_seen", InputPrivacyKeyStatusTimestamp()),
            ("forwards", InputPrivacyKeyForwards()),
            ("calls", InputPrivacyKeyPhoneCall()),
        ]:
            try:
                await client(SetPrivacyRequest(key=key, rules=[InputPrivacyValueDisallowAll()]))
                await db.log_warmup(account_id, f"privacy_{name}", "hidden", "ok")
                await asyncio.sleep(random.randint(2, 5))
            except Exception as e:
                await db.log_warmup(account_id, f"privacy_{name}", "—", "error", str(e))

        return True
    except Exception as e:
        await db.log_warmup(account_id, "profile_setup", "—", "error", str(e))
        return False


# ===== ГЛАВНАЯ ФУНКЦИЯ =====


# ===== ЭКРАН ТЕЛЕФОНА ДЛЯ GUI (наблюдатель: только публикует состояние, действия не меняет) =====

_SCREEN_CACHE_DIR = Path(DATA_DIR) / "cache" / "warm_phone"
_SCREENS: dict = {}
_SCREENS_LOCK = asyncio.Lock()


def _screen_now_hm():
    return datetime.now().strftime("%H:%M")


def _entity_title(entity):
    t = getattr(entity, "title", None) or ""
    if t:
        return t
    parts = [getattr(entity, "first_name", "") or "", getattr(entity, "last_name", "") or ""]
    name = " ".join(x for x in parts if x).strip()
    if name:
        return name
    uname = getattr(entity, "username", None)
    return f"@{uname}" if uname else "Telegram"


def _entity_subtitle(entity):
    status = getattr(entity, "status", None)
    if status is not None:
        if type(status).__name__ == "UserStatusOnline":
            return "в сети"
        was = getattr(status, "was_online", None)
        if was is not None:
            try:
                return "был(а) " + was.strftime("%H:%M")
            except Exception:
                pass
        return ""
    n = getattr(entity, "subscribers_count", None) or getattr(entity, "participants_count", None)
    if n:
        try:
            n = int(n)
        except Exception:
            return ""
        return f"{n} участников" if getattr(entity, "megagroup", False) else f"{n} подписчиков"
    return ""


async def _avatar_file(client, entity):
    eid = getattr(entity, "id", None)
    if not eid:
        return ""
    rel = f"avatars/{int(eid)}.jpg"
    path = _SCREEN_CACHE_DIR / rel
    if path.exists():
        return rel
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if await client.download_profile_photo(entity, file=str(path)):
            return rel
    except Exception:
        pass
    return ""


async def _photo_file(client, entity_id, msg):
    if not getattr(msg, "photo", None):
        return ""
    rel = f"photos/{int(entity_id or 0)}_{int(getattr(msg, 'id', 0) or 0)}.jpg"
    path = _SCREEN_CACHE_DIR / rel
    if path.exists():
        return rel
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if await client.download_media(msg, file=str(path)):
            return rel
    except Exception:
        pass
    return ""


def _msg_to_dict(msg, photo_name=""):
    out = bool(getattr(msg, "out", False))
    d = {"id": int(getattr(msg, "id", 0) or 0), "out": out,
         "text": getattr(msg, "message", "") or "", "photo": photo_name,
         "reactions": [], "ticks": 1 if out else 0, "time": "", "date": ""}
    dt = getattr(msg, "date", None)
    if dt is not None:
        try:
            d["time"] = dt.strftime("%H:%M")
            d["date"] = dt.strftime("%Y-%m-%d")
        except Exception:
            pass
    try:
        mr = getattr(msg, "reactions", None)
        for r in (getattr(mr, "results", []) if mr else []):
            emo = getattr(getattr(r, "reaction", None), "emoticon", "") or ""
            if emo:
                d["reactions"].append({"emoji": emo, "count": int(getattr(r, "count", 1) or 1),
                                        "me": getattr(r, "chosen_order", None) is not None})
    except Exception:
        pass
    return d


async def _persist_screen(account_id):
    st = _SCREENS.get(int(account_id))
    if st is None:
        return
    try:
        await db.save_warmup_screen(int(account_id), st)
    except Exception:
        pass


async def screen_set(account_id, **kw):
    """Merge fields into the account screen-state and persist it for the GUI."""
    aid = int(account_id)
    async with _SCREENS_LOCK:
        st = _SCREENS.get(aid)
        if st is None:
            st = {"kind": "chat", "phase": "idle", "chat": None, "messages": [], "dialogs": [],
                  "typing_text": "", "error": "", "wait_seconds": 0, "profile": None, "updated": 0}
            _SCREENS[aid] = st
        st.update(kw)
        st["updated"] = int(datetime.now().timestamp())
    await _persist_screen(aid)
    return _SCREENS.get(aid)


async def screen_open_chat(client, account_id, entity, phase="idle", msgs=None, title_override=None):
    """Refresh the phone screen for `entity`: header + last 15 real messages.

    Uses get_messages only — rendering must never send read acknowledgements.
    """
    try:
        if msgs is None:
            try:
                msgs = await client.get_messages(entity, limit=15)
            except Exception:
                msgs = []
        msgs = list(reversed(list(msgs or [])))
        out_msgs = []
        photos_left = 6
        for m in msgs:
            photo = ""
            if getattr(m, "photo", None) and photos_left > 0:
                photo = await _photo_file(client, getattr(entity, "id", 0), m)
                if photo:
                    photos_left -= 1
            out_msgs.append(_msg_to_dict(m, photo))
        chat = {"id": int(getattr(entity, "id", 0) or 0),
                "title": title_override or _entity_title(entity),
                "subtitle": "" if title_override else _entity_subtitle(entity),
                "photo": await _avatar_file(client, entity)}
        await screen_set(account_id, kind="chat", phase=phase, chat=chat,
                         messages=out_msgs, typing_text="", error="")
        if out_msgs:
            _lm = out_msgs[-1]
            await _dialogs_touch(account_id, chat["id"],
                                 _lm.get("text") or ("📷 Фото" if _lm.get("photo") else ""),
                                 _lm.get("out"), _lm.get("time") or "")
        return chat
    except Exception:
        return None


async def screen_typing(account_id, text):
    await screen_set(account_id, phase="typing", typing_text=text or "")


async def screen_sent(account_id, msg_id, text):
    """Append our just-sent message (real id/time from the send result) to the screen."""
    aid = int(account_id)
    async with _SCREENS_LOCK:
        st = _SCREENS.get(aid)
        if st is None:
            return
        st.setdefault("messages", []).append(
            {"id": int(msg_id or 0), "out": True, "text": text or "", "photo": "",
             "reactions": [], "ticks": 1, "time": _screen_now_hm(),
             "date": datetime.now().strftime("%Y-%m-%d")})
        st["messages"] = st["messages"][-30:]
        st["phase"] = "idle"
        st["typing_text"] = ""
        st["updated"] = int(datetime.now().timestamp())
        _chat_id = int((st.get("chat") or {}).get("id") or 0)
    await _persist_screen(aid)
    await _dialogs_touch(aid, _chat_id, text or "", True, _screen_now_hm())


async def screen_reaction(account_id, msg_id, emoji):
    """Attach a reaction to a message — only after SendReactionRequest succeeded."""
    aid = int(account_id)
    async with _SCREENS_LOCK:
        st = _SCREENS.get(aid)
        if st is None:
            return
        for m in st.get("messages", []):
            if int(m.get("id") or 0) == int(msg_id or 0):
                m["reactions"] = [r for r in m.get("reactions", []) if r.get("emoji") != emoji]
                m["reactions"].append({"emoji": emoji, "count": 1, "me": True})
                break
        st["phase"] = "idle"
        st["updated"] = int(datetime.now().timestamp())
    await _persist_screen(aid)


async def screen_error(account_id, text_ru):
    await screen_set(account_id, phase="error", error=text_ru or "Ошибка", typing_text="")


async def screen_wait(account_id, seconds):
    await screen_set(account_id, phase="waiting", wait_seconds=int(seconds or 0), typing_text="")


def screens_snapshot():
    """In-memory screen states {account_id: state} (API merges these over the DB copies)."""
    return {int(k): dict(v) for k, v in _SCREENS.items()}


_WEEKDAYS_RU = ["пн", "вт", "ср", "чт", "пт", "сб", "вс"]


def _dialog_time_label(dt):
    if dt is None:
        return ""
    try:
        now = datetime.now(dt.tzinfo) if dt.tzinfo else datetime.now()
        delta = (now.date() - dt.date()).days
        if delta <= 0:
            return dt.strftime("%H:%M")
        if delta == 1:
            return "Вчера"
        if delta < 7:
            return _WEEKDAYS_RU[dt.weekday()]
        return dt.strftime("%d.%m.%y")
    except Exception:
        return ""


def _preview_text(msg):
    txt = (getattr(msg, "message", "") or "").replace("\n", " ").strip()
    txt = " ".join(txt.split())
    if txt:
        return txt
    media = getattr(msg, "media", None)
    if media is not None:
        tn = type(media).__name__
        if "Photo" in tn:
            return "📷 Фото"
        doc = getattr(media, "document", None)
        if doc is not None:
            for a in getattr(doc, "attributes", []) or []:
                an = type(a).__name__
                if an == "DocumentAttributeVideo":
                    return "📹 Видео"
                if an == "DocumentAttributeAudio":
                    return "🎵 Аудио"
            return "📎 Файл"
        if "WebPage" in tn:
            return "🔗 Ссылка"
        return "📎 Вложение"
    if getattr(msg, "sticker", None) is not None:
        return "Стикер"
    return ""


async def _dialogs_touch(account_id, chat_id, last_text, out, time_hm):
    """Local (no-request) update of one dialog row: preview/time + move to top (unless pinned)."""
    aid = int(account_id)
    if not chat_id:
        return
    async with _SCREENS_LOCK:
        st = _SCREENS.get(aid)
        if st is None:
            return
        dlgs = st.get("dialogs") or []
        for i, d in enumerate(dlgs):
            if int(d.get("id") or 0) == int(chat_id):
                d["last_text"] = last_text or ""
                d["last_time"] = time_hm or ""
                d["last_out"] = bool(out)
                d["last_read"] = False
                if i > 0 and not d.get("pinned"):
                    dlgs.insert(0, dlgs.pop(i))
                break
        st["dialogs"] = dlgs
    await _persist_screen(aid)


async def screen_open_list(client, account_id, me=None):
    """Snapshot of the REAL dialog list via get_dialogs (no read marks, no extra sends).

    Stored in the screen state (persisted to DB): title/photo/unread/pinned/muted/
    verified + last-message preview/time/out/read for the phone's chat list.
    """
    try:
        if me is None:
            me = await client.get_me()
        me_id = int(getattr(me, "id", 0) or 0)
        dialogs = await client.get_dialogs(limit=30)
    except Exception:
        return None
    entries = []
    photos_left = 20
    now = datetime.now()
    for dlg in dialogs or []:
        ent = getattr(dlg, "entity", None)
        if ent is None or int(getattr(ent, "id", 0) or 0) == me_id:
            continue
        msg = getattr(dlg, "message", None)
        last_text = _preview_text(msg) if msg else ""
        if msg is not None and not getattr(msg, "out", False) and getattr(ent, "megagroup", False):
            sender = getattr(msg, "sender", None)
            sname = (getattr(sender, "first_name", "") or "").strip() if sender else ""
            if sname and last_text:
                last_text = f"{sname}: {last_text}"
        muted = False
        try:
            ns = getattr(ent, "notify_settings", None)
            mu = getattr(ns, "mute_until", None) if ns else None
            muted = bool(mu is not None and mu > now)
        except Exception:
            muted = False
        photo = ""
        if photos_left > 0:
            photo = await _avatar_file(client, ent)
            if photo:
                photos_left -= 1
        entries.append({
            "id": int(getattr(ent, "id", 0) or 0),
            "title": _entity_title(ent),
            "photo": photo,
            "unread": int(getattr(dlg, "unread_count", 0) or 0),
            "pinned": bool(getattr(dlg, "pinned", False)),
            "muted": muted,
            "verified": bool(getattr(ent, "verified", False)),
            "last_text": last_text,
            "last_time": _dialog_time_label(getattr(msg, "date", None)) if msg else "",
            "last_out": bool(getattr(msg, "out", False)) if msg else False,
            "last_read": bool(getattr(msg, "read", False)) if msg else False,
        })
    await screen_set(account_id, kind="list", phase="idle", dialogs=entries, typing_text="", error="")
    return entries


async def warmup_account(account_id):
    """Run today's warmup plan for one account. Returns a result dict,
    never raises. connect()+is_user_authorized() instead of interactive
    client.start() (which hung the whole server event loop on a bad
    session); presence, inter-account dialogue, AI group texts and a
    FloodWait-aware loop; guaranteed disconnect in finally."""
    if account_id in _WARMUP_RUNNING:
        return {"ok": True, "skipped": True, "reply": "⏳ Прогрев этого аккаунта уже идёт"}
    _WARMUP_RUNNING.add(account_id)
    client = None
    try:
        async with db.aiosqlite.connect(db.DB_PATH) as conn:
            conn.row_factory = db.aiosqlite.Row
            cur = await conn.execute("SELECT * FROM accounts WHERE id=?", (account_id,))
            acc_row = await cur.fetchone()
        if not acc_row:
            return {"ok": False, "error": f"Аккаунт #{account_id} не найден"}

        from core.tg_accounts import _cfg

        try:
            api_id, api_hash = await _cfg()
        except Exception as e:
            await db.log_warmup(account_id, "config", "—", "error", str(e)[:200])
            return {"ok": False, "error": str(e)[:300]}

        session_path = resolve_session_path(acc_row["session_file"])

        warm = await db.get_warmup(account_id)
        if not warm:
            await db.upsert_warmup(account_id, day=1, status="cold")
            warm = await db.get_warmup(account_id)
        day = int(warm[2] or 1)
        status = warm[6]
        last_full = warm[5]

        if last_full:
            try:
                last_dt = datetime.fromisoformat(str(last_full))
                delta = datetime.now() - last_dt
                if delta < timedelta(hours=24):
                    left = 24 - delta.total_seconds() / 3600
                    await db.log_warmup(account_id, "skip", f"cooldown: {left:.1f}h left", "ok")
                    return {"ok": True, "skipped": True, "day": day,
                            "reply": f"⏳ Кулдаун прогрева: осталось {left:.1f} ч (идёт день {day})"}
            except Exception:
                pass
        if status == "warmed" and day >= 7:
            await db.log_warmup(account_id, "skip", f"already warmed day={day}", "ok")
            return {"ok": True, "skipped": True, "day": day, "reply": "✅ Аккаунт уже полностью прогрет (день 7)"}

        plan = DAY_PLANS.get(day, DAY_PLANS[7])
        limit = plan["limit"]
        actions_list = plan["actions"]
        print(f"[warmup] аккаунт {account_id}, день {day} ({plan['name']}), лимит: {limit}")
        await db.log_warmup(account_id, "start", f"day={day} plan={plan['name']} limit={limit}", "ok")

        from core import proxies as _proxies
        try:
            proxy_row = await _proxies.ensure_account_proxy(account_id)
        except _proxies.ProxyRequiredError as e:
            await db.log_warmup(account_id, "proxy_pause", "—", "error", str(e)[:250])
            print(f"[warmup] аккаунт {account_id} на паузе: {e}")
            return {"ok": False, "paused": True, "error": str(e)}
        client = TelegramClient(session_path, api_id, api_hash, **_proxies.telethon_kwargs(proxy_row))
        await asyncio.wait_for(client.connect(), timeout=30)
        if not await client.is_user_authorized():
            await db.log_warmup(account_id, "login", "—", "error", "session not authorized")
            return {"ok": False, "error": "Сессия аккаунта не авторизована (Telegram мог отозвать вход). Зайди заново по QR во вкладке «📱 TG-аккаунты»."}

        me = await client.get_me()
        await db.log_warmup(account_id, "login", f"@{me.username}", "ok")
        print(f"[warmup] залогинен: {me.first_name} (@{me.username})")

        try:
            await screen_open_list(client, account_id, me)
        except Exception:
            pass

        # Presence: appear online like a real app session.
        try:
            await client(UpdateStatusRequest(offline=False))
            await db.log_warmup(account_id, "online", "—", "ok")
        except Exception:
            pass

        actions = 0
        if day == 1:
            await setup_profile(client, account_id)
            actions += 3
            await asyncio.sleep(random.randint(10, 20))

        # Dialogue between OWN accounts — strongest trust signal for outreach.
        try:
            if await action_inter_account(client, account_id, api_id, api_hash, me):
                actions += 1
                await db.inc_warmup_action(account_id)
        except Exception as e:
            print(f"[warmup] inter_account: {e}")
        await asyncio.sleep(random.randint(10, 25))

        chat_texts = None
        saved_texts = None
        stopped = False
        paused_out = False
        for _ in range(limit):
            if actions >= limit or not actions_list:
                break
            if account_id in _WARMUP_STOP:
                stopped = True
                await db.log_warmup(account_id, "stop", f"actions={actions}", "ok")
                break
            if account_id in _WARMUP_PAUSED:
                await db.log_warmup(account_id, "pause", "—", "ok")
                waited = 0
                while account_id in _WARMUP_PAUSED and account_id not in _WARMUP_STOP and waited < 3600:
                    await asyncio.sleep(5)
                    waited += 5
                if account_id in _WARMUP_STOP:
                    stopped = True
                    await db.log_warmup(account_id, "stop", f"actions={actions}", "ok")
                    break
                if account_id in _WARMUP_PAUSED:
                    paused_out = True
                    break
                await db.log_warmup(account_id, "resume", "—", "ok")
            action_name = random.choice(actions_list)
            try:
                if action_name == "subscribe_random":
                    ok = await action_subscribe_random(client, account_id)
                elif action_name == "join_chat":
                    ok = await action_join_chat(client, account_id)
                elif action_name == "read":
                    ok = await action_read(client, account_id)
                elif action_name == "react":
                    ok = await action_react(client, account_id)
                elif action_name == "view_profile":
                    ok = await action_view_profile(client, account_id)
                elif action_name == "saved_msg":
                    if saved_texts is None:
                        saved_texts = await _ai_saved_texts()
                    ok = await action_saved_msg(client, account_id, saved_texts)
                elif action_name == "chat_msg":
                    if chat_texts is None:
                        chat_texts = await _ai_chat_texts()
                    ok = await action_chat_msg(client, account_id, chat_texts)
                else:
                    ok = False
                if ok:
                    actions += 1
                    await db.inc_warmup_action(account_id)
            except FloodWaitError as e:
                wait_s = min(int(getattr(e, "seconds", 60) or 60), 900)
                await db.log_warmup(account_id, "floodwait", action_name, "error", f"{wait_s}s")
                await screen_wait(account_id, wait_s)
                print(f"[warmup] FloodWait {wait_s}s на {action_name}, жду…")
                await asyncio.sleep(wait_s + random.randint(5, 30))
            except Exception as e:
                print(f"[warmup] action {action_name}: {e}")
            await asyncio.sleep(random.randint(15, 45))

        if stopped:
            return {"ok": True, "stopped": True, "day": day, "actions": actions,
                    "reply": f"⏹ Прогрев остановлен вручную на дне {day} (действий: {actions}). День не засчитан."}
        if paused_out:
            return {"ok": True, "paused": True, "day": day, "actions": actions,
                    "reply": f"⏸ Прогрев на паузе (день {day}, действий: {actions}). День не засчитан."}

        new_day = min(day + 1, 7)
        new_status = "warmed" if new_day >= 7 else "warming"
        await db.upsert_warmup(account_id, day=new_day, status=new_status)
        await db.set_warmup_day_completed(account_id)
        await db.log_warmup(account_id, "finish", f"day {day} → {new_day} actions={actions}", "ok")
        print(f"[warmup] аккаунт {account_id}: {day} → {new_day}, действий: {actions}")
        return {"ok": True, "day": day, "new_day": new_day, "actions": actions,
                "reply": f"✅ Прогрев дня {day} завершён: действий {actions}. Теперь день {new_day}."}
    except Exception as e:
        try:
            await db.log_warmup(account_id, "critical", "—", "error", str(e)[:300])
        except Exception:
            pass
        return {"ok": False, "error": f"Прогрев упал: {e}"[:300]}
    finally:
        if client is not None:
            try:
                await client(UpdateStatusRequest(offline=True))
            except Exception:
                pass
            try:
                await client.disconnect()
            except Exception:
                pass
        _WARMUP_RUNNING.discard(account_id)
        _WARMUP_PAUSED.discard(account_id)
        _WARMUP_STOP.discard(account_id)


async def warmup_all():
    """Warm every active account sequentially; returns list of result dicts."""
    results = []
    async with db.aiosqlite.connect(db.DB_PATH) as conn:
        cur = await conn.execute("SELECT id FROM accounts WHERE status='active'")
        accounts = await cur.fetchall()
    for (acc_id,) in accounts:
        try:
            res = await warmup_account(acc_id)
        except Exception as e:  # warmup_account itself never raises; belt & braces
            res = {"ok": False, "error": str(e)}
            try:
                await db.log_warmup(acc_id, "critical", "—", "error", str(e)[:300])
            except Exception:
                pass
        results.append({"account_id": acc_id, **res})
        await asyncio.sleep(30)
    return results
