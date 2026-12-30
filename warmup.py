import asyncio
import random
import os
import urllib.request
from datetime import datetime, date, timedelta
from telethon import TelegramClient, functions
from telethon.tl.functions.channels import JoinChannelRequest, GetParticipantRequest
from telethon.tl.functions.messages import SendReactionRequest
from telethon.tl.functions.users import GetFullUserRequest
from telethon.tl.functions.account import (
    UpdateProfileRequest,
    UpdateBirthdayRequest,
    SetPrivacyRequest,
    UpdateUsernameRequest,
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
            print(f"[warmup] подписка @{ch} ✅")
            return True
        except UserNotParticipantError:
            await db.log_warmup(account_id, "subscribe", f"@{ch}", "error", "не участник")
            return False
    except FloodWaitError as e:
        await db.log_warmup(account_id, "subscribe", f"@{ch}", "error", f"FloodWait {e.seconds}s")
        return False
    except Exception as e:
        await db.log_warmup(account_id, "subscribe", f"@{ch}", "error", str(e))
        return False


async def action_join_chat(client, account_id):
    """Вступление в случайный чат"""
    chat = random.choice(ALL_CHATS)
    try:
        entity = await client.get_entity(chat)
        await client(JoinChannelRequest(entity))
        await db.log_warmup(account_id, "join_chat", f"@{chat}", "ok")
        print(f"[warmup] чат @{chat} ✅")
        return True
    except Exception as e:
        await db.log_warmup(account_id, "join_chat", f"@{chat}", "error", str(e))
        return False


async def action_read(client, account_id):
    """Чтение ленты канала"""
    ch = random.choice(ALL_CHANNELS)
    try:
        entity = await client.get_entity(ch)
        async for msg in client.iter_messages(entity, limit=3):
            pass
        await db.log_warmup(account_id, "read", f"@{ch}", "ok")
        return True
    except Exception as e:
        await db.log_warmup(account_id, "read", f"@{ch}", "error", str(e))
        return False


async def action_react(client, account_id):
    """Реакция на случайный пост"""
    ch = random.choice(ALL_CHANNELS)
    try:
        entity = await client.get_entity(ch)
        async for msg in client.iter_messages(entity, limit=5):
            if msg.id:
                emoji = random.choice(REACTIONS)
                await client(SendReactionRequest(
                    peer=entity,
                    msg_id=msg.id,
                    reaction=[ReactionEmoji(emoticon=emoji)]
                ))
                await db.log_warmup(account_id, "react", f"@{ch}", "ok")
                print(f"[warmup] реакция {emoji} в @{ch}")
                return True
        return False
    except Exception as e:
        await db.log_warmup(account_id, "react", f"@{ch}", "error", str(e))
        return False


async def action_view_profile(client, account_id):
    """Просмотр профиля случайного юзера из чатов"""
    chat = random.choice(ALL_CHATS)
    try:
        entity = await client.get_entity(chat)
        users = []
        async for user in client.iter_participants(entity, limit=20):
            if user.username and not user.bot:
                users.append(user)
        if not users:
            return False
        target = random.choice(users)
        await client(GetFullUserRequest(target))
        await db.log_warmup(account_id, "view_profile", f"@{target.username}", "ok")
        print(f"[warmup] профиль @{target.username}")
        return True
    except Exception as e:
        await db.log_warmup(account_id, "view_profile", "—", "error", str(e))
        return False


async def action_saved_msg(client, account_id):
    """Сообщение в «Избранное»"""
    try:
        text = random.choice(SAVED_TEXTS)
        await client.send_message("me", text)
        await db.log_warmup(account_id, "saved_msg", "me", "ok")
        print(f"[warmup] избранное: {text}")
        return True
    except Exception as e:
        await db.log_warmup(account_id, "saved_msg", "me", "error", str(e))
        return False


async def action_chat_msg(client, account_id):
    """Сообщение в случайный чат"""
    chat = random.choice(ALL_CHATS)
    try:
        entity = await client.get_entity(chat)
        text = random.choice(CHAT_TEXTS)
        await client.send_message(entity, text)
        await db.log_warmup(account_id, "chat_msg", f"@{chat}", "ok")
        print(f"[warmup] сообщение в @{chat}: {text}")
        return True
    except ChatWriteForbiddenError:
        await db.log_warmup(account_id, "chat_msg", f"@{chat}", "error", "нет прав писать")
        return False
    except Exception as e:
        await db.log_warmup(account_id, "chat_msg", f"@{chat}", "error", str(e))
        return False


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

        # Аватарка
        avatar_url = random.choice(AVATARS)
        try:
            os.makedirs("media", exist_ok=True)
            avatar_path = f"media/avatar_{account_id}.jpg"
            req = urllib.request.Request(avatar_url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=15) as resp, open(avatar_path, "wb") as f:
                f.write(resp.read())
            await client(UploadProfilePhotoRequest(file=await client.upload_file(avatar_path)))
            await db.log_warmup(account_id, "profile_avatar", avatar_url, "ok")
            try:
                os.remove(avatar_path)
            except:
                pass
        except Exception as e:
            await db.log_warmup(account_id, "profile_avatar", "—", "error", str(e))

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

async def warmup_account(account_id):
    async with db.aiosqlite.connect(db.DB_PATH) as conn:
        cur = await conn.execute("SELECT * FROM accounts WHERE id=?", (account_id,))
        acc_row = await cur.fetchone()

    if not acc_row:
        print(f"[warmup] аккаунт {account_id} не найден")
        return

    cfg = await db.get_all_settings()
    api_id = int(cfg["api_id"])
    api_hash = cfg["api_hash"]

    session_path = acc_row[2]
    if not session_path.startswith("sessions/"):
        session_path = f"sessions/{session_path}"

    # ===== ПРОВЕРКА КД =====
    warm = await db.get_warmup(account_id)
    day = 1
    status = "cold"

    if not warm:
        await db.upsert_warmup(account_id, day=1, status="cold")
        warm = await db.get_warmup(account_id)
        day = 1
        status = "cold"
    else:
        last_full = warm[5]
        day = warm[2]
        status = warm[6]

        if last_full:
            try:
                last_dt = datetime.fromisoformat(last_full)
                delta = datetime.now() - last_dt
                if delta < timedelta(hours=24):
                    hours_left = 24 - delta.total_seconds() / 3600
                    print(f"[warmup] аккаунт {account_id}: КД, осталось {hours_left:.1f} ч")
                    await db.log_warmup(account_id, "skip", f"cooldown: {hours_left:.1f}h left", "ok")
                    return
            except Exception as e:
                print(f"[warmup] ошибка парсинга даты: {e}")

        if status == "warmed" and day >= 7:
            print(f"[warmup] аккаунт {account_id}: уже warmed")
            await db.log_warmup(account_id, "skip", f"already warmed day={day}", "ok")
            return

    # ===== ПЛАН НА ДЕНЬ =====
    plan = DAY_PLANS.get(day, DAY_PLANS[7])
    limit = plan["limit"]
    actions_list = plan["actions"]

    print(f"[warmup] аккаунт {account_id}, день {day} ({plan['name']}), лимит: {limit}")
    await db.log_warmup(account_id, "start", f"day={day} plan={plan['name']} limit={limit}", "ok")

    client = TelegramClient(session_path, api_id, api_hash)
    await client.start()

    me = await client.get_me()
    print(f"[warmup] залогинен: {me.first_name} (@{me.username})")
    await db.log_warmup(account_id, "login", f"@{me.username}", "ok")

    actions = 0

    # День 1 — всегда профиль
    if day == 1:
        await setup_profile(client, account_id)
        actions += 3
        await asyncio.sleep(random.randint(10, 20))

    # Выполняем действия по плану
    for _ in range(limit):
        if actions >= limit:
            break
        if not actions_list:
            break

        action = random.choice(actions_list)

        try:
            if action == "subscribe_random":
                ok = await action_subscribe_random(client, account_id)
            elif action == "join_chat":
                ok = await action_join_chat(client, account_id)
            elif action == "read":
                ok = await action_read(client, account_id)
            elif action == "react":
                ok = await action_react(client, account_id)
            elif action == "view_profile":
                ok = await action_view_profile(client, account_id)
            elif action == "saved_msg":
                ok = await action_saved_msg(client, account_id)
            elif action == "chat_msg":
                ok = await action_chat_msg(client, account_id)
            else:
                ok = False

            if ok:
                actions += 1
                await db.inc_warmup_action(account_id)

        except Exception as e:
            print(f"[warmup] action {action}: {e}")

        await asyncio.sleep(random.randint(15, 45))

    # ===== ДЕНЬ ЗАВЕРШЁН =====
    new_day = min(day + 1, 7)
    new_status = "warmed" if new_day >= 7 else "warming"
    await db.upsert_warmup(account_id, day=new_day, status=new_status)
    await db.set_warmup_day_completed(account_id)
    await db.log_warmup(account_id, "finish", f"day {day} → {new_day} actions={actions}", "ok")

    print(f"[warmup] аккаунт {account_id}: {day} → {new_day}, действий: {actions}")
    await client.disconnect()


async def warmup_all():
    async with db.aiosqlite.connect(db.DB_PATH) as conn:
        cur = await conn.execute("SELECT id FROM accounts WHERE status='active'")
        accounts = await cur.fetchall()

    for (acc_id,) in accounts:
        try:
            await warmup_account(acc_id)
        except Exception as e:
            print(f"[warmup] аккаунт {acc_id}: {e}")
            await db.log_warmup(acc_id, "critical", "—", "error", str(e))
        await asyncio.sleep(60)