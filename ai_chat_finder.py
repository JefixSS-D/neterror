import asyncio
import os
import random
import re
import time
from openai import OpenAI
from telethon import TelegramClient, functions
import database as db
from core.paths import resolve_session_path

# ===== КЛЮЧИ ДЛЯ АВТОПОИСКА =====
AUTO_SEARCH_QUERIES = [
    "вейп", "vape", "одноразки", "жижи", "под системы",
    "барахолка", "товарка", "реселл", "продам", "куплю",
    "кроссовки", "одежда", "iphone", "apple",
    "мемы", "крипта", "работа", "фриланс", "подработка",
    "знакомства", "чат", "общение", "флудилка",
    "минск", "брест", "гомель", "гродно", "витебск", "могилев",
]

# ===== ФИЛЬТР БЕЛАРУСИ =====
BELARUS_KEYWORDS = [
    # Страна
    "беларусь", "белоруссия", "belarus", "рб", "by", "🇧🇾",
    # Города
    "минск", "брест", "гомель", "гродно", "витебск", "могилёв", "могилев",
    "бобруйск", "барановичи", "борисов", "пинск", "мозырь", "солигорск",
    "жодино", "молодечно", "лида", "орша", "полоцк", "новополоцк",
    "речица", "светлогорск", "жлобин", "калинковичи", "рогачёв", "рогачев",
    "осиповичи", "горки", "кричев", "климовичи", "костюковичи", "быхов",
    "славгород", "кировск", "пуховичи", "марьина горка", "столбцы",
    "дзержинск", "фаниполь", "лого́йск", "логойск", "березино", "червень",
    "смолевичи", "крупки", "лепель", "чашники", "новолукомль",
    "заславль", "колодищи", "боровляны", "смолевичи",
    "барановичи", "кобрин", "берёза", "берёзовский", "ивацевичи",
    "лунинец", "столин", "пружаны", "жабинка", "каменец", "малорита",
    "высокое", "шерешево", "антополь", "дивин",
    # Регионы
    "брестская", "гомельская", "гродненская", "витебская",
    "могилёвская", "могилевская", "минская",
]

# ===== БАТЧ-ПРОМТ =====
BATCH_PROMPT = """Оцени Telegram-чаты по шкале 0-10 насколько они подходят для молодых людей 15-25 лет, которые могут быть заинтересованы в акциях или заработке.

Чаты:
{chats}

Ответь ТОЛЬКО числами от 0 до 10, по одному на строку, в том же порядке. Ничего больше. Пример:
8
3
7
"""

# ===== ПРОКСИ (KYMA) =====
PROXY_ENDPOINTS = [
    {
        "name": "Kyma",
        "url": "https://kymaapi.com/v1",
        "key": os.environ.get("KYMA_API_KEY", ""),
        "model": "qwen-3.6-plus",
    },
]

# ===== ГЛОБАЛЬНЫЕ ФЛАГИ =====
current_proxy_idx = 0
consecutive_errors = 0
ai_stopped = False


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] [ai] {msg}")


def is_belarus(title):
    """Проверяет, что чат из Беларуси"""
    title_lower = title.lower()
    return any(kw in title_lower for kw in BELARUS_KEYWORDS)


def get_proxy():
    return PROXY_ENDPOINTS[current_proxy_idx]


def next_proxy():
    global current_proxy_idx
    current_proxy_idx = (current_proxy_idx + 1) % len(PROXY_ENDPOINTS)
    log(f"→ Переключаюсь на {get_proxy()['name']}")


async def ai_rate_batch(titles):
    global consecutive_errors, ai_stopped

    if ai_stopped:
        return [3] * len(titles)

    proxy = get_proxy()
    log(f"Отправляю {len(titles)} чатов в {proxy['name']}...")

    chats_text = "\n".join([f"{i+1}. {t}" for i, t in enumerate(titles)])
    prompt = BATCH_PROMPT.format(chats=chats_text)

    try:
        client = OpenAI(
            base_url=proxy["url"],
            api_key=proxy["key"],
            timeout=60.0,
        )

        response = client.chat.completions.create(
            model=proxy["model"],
            messages=[{"role": "user", "content": prompt}],
            temperature=0.1,
            max_tokens=200,
        )

        result = response.choices[0].message.content.strip()
        log(f"Ответ получен: {result[:80]}...")

        ratings = []
        for line in result.split("\n"):
            line = line.strip()
            m = re.search(r"\b(10|[0-9])\b", line)
            if m:
                ratings.append(int(m.group(1)))

        while len(ratings) < len(titles):
            ratings.append(5)

        consecutive_errors = 0
        return ratings[:len(titles)]

    except Exception as e:
        consecutive_errors += 1
        log(f"Ошибка {proxy['name']}: {str(e)[:150]}")

        if consecutive_errors >= 3:
            log(f"3 ошибки подряд — переключаюсь на другой прокси")
            next_proxy()
            consecutive_errors = 0

            if current_proxy_idx == 0:
                log("Все прокси мертвы — останавливаю ИИ-оценку")
                ai_stopped = True

        return [3] * len(titles)


async def auto_search_and_rate():
    global ai_stopped, consecutive_errors

    ai_stopped = False
    consecutive_errors = 0

    cfg = await db.get_all_settings()
    api_id = int(cfg["api_id"])
    api_hash = cfg["api_hash"]

    acc = await db.get_active_account()
    if not acc:
        log("Нет активных аккаунтов")
        return

    session_path = resolve_session_path(acc[2])

    from core import proxies as _proxies
    try:
        _kw = await _proxies.client_kwargs_for_account(acc[0])
    except _proxies.ProxyRequiredError as e:
        log(str(e))
        return
    client = TelegramClient(session_path, api_id, api_hash, **_kw)
    await client.connect()
    if not await client.is_user_authorized():
        log("Сессия не авторизована — перевойди в аккаунт по QR")
        await client.disconnect()
        return

    log(f"=== ЭТАП 1: ПОИСК ЧАТОВ ({len(AUTO_SEARCH_QUERIES)} ключей) ===")

    found_chats = {}

    for i, q in enumerate(AUTO_SEARCH_QUERIES, 1):
        try:
            result = await client(functions.contacts.SearchRequest(q=q, limit=30))
            new_count = 0
            for chat in result.chats:
                if hasattr(chat, 'username') and chat.username:
                    if chat.username not in found_chats:
                        found_chats[chat.username] = {
                            "id": getattr(chat, 'id', None),
                            "username": chat.username,
                            "title": getattr(chat, 'title', ''),
                            "members": getattr(chat, 'participants_count', 0) or 0,
                        }
                        new_count += 1
            log(f"[{i}/{len(AUTO_SEARCH_QUERIES)}] '{q}': +{new_count} (всего {len(found_chats)})")
        except Exception as e:
            log(f"[{i}/{len(AUTO_SEARCH_QUERIES)}] '{q}': ошибка {str(e)[:60]}")

        await asyncio.sleep(random.uniform(0.5, 1.5))

    log(f"=== ПОИСК ЗАВЕРШЁН: {len(found_chats)} уникальных чатов ===")

    if not found_chats:
        log("Ничего не найдено")
        await client.disconnect()
        return

    # ===== ФИЛЬТР ПО БЕЛАРУСИ =====
    log("=== ЭТАП 2: ФИЛЬТР БЕЛАРУСИ ===")

    belarus_chats = []
    skipped_country = 0

    for chat in found_chats.values():
        if is_belarus(chat["title"]):
            belarus_chats.append(chat)
        else:
            skipped_country += 1

    log(f"Чатов из Беларуси: {len(belarus_chats)}, отброшено: {skipped_country}")

    if not belarus_chats:
        log("Белорусских чатов не найдено")
        await client.disconnect()
        return

    # ===== ФИЛЬТР ПО КЛЮЧЕВЫМ СЛОВАМ =====
    log("=== ЭТАП 3: ФИЛЬТР ПО ТЕМАТИКЕ ===")

    HIGH_VALUE = ["вейп", "vape", "барахолка", "товарка", "реселл",
                  "продам", "куплю", "обмен", "кроссовки", "одежда",
                  "iphone", "айфон", "работа", "фриланс", "подработка"]

    relevant = []
    skipped_theme = 0

    for chat in belarus_chats:
        title_lower = chat["title"].lower()
        if any(kw in title_lower for kw in HIGH_VALUE):
            relevant.append(chat)
        else:
            chat["rating"] = 3
            skipped_theme += 1

    log(f"Релевантных: {len(relevant)}, не по теме: {skipped_theme}")

    log(f"=== ЭТАП 4: ОЦЕНКА ЧЕРЕЗ ИИ (батчи по 10) ===")

    BATCH_SIZE = 10
    rated = []

    for chat in belarus_chats:
        if chat not in relevant:
            rated.append(chat)

    total_batches = (len(relevant) + BATCH_SIZE - 1) // BATCH_SIZE if relevant else 0

    for i in range(0, len(relevant), BATCH_SIZE):
        if ai_stopped:
            log(f"ИИ остановлен — остальные чаты получают рейтинг 3")
            for chat in relevant[i:]:
                chat["rating"] = 3
                rated.append(chat)
            break

        batch = relevant[i:i+BATCH_SIZE]
        titles = [c["title"] for c in batch]

        log(f"Батч {i//BATCH_SIZE + 1}/{total_batches} ({len(batch)} чатов)")

        ratings = await ai_rate_batch(titles)

        for chat, rating in zip(batch, ratings):
            chat["rating"] = rating
            rated.append(chat)
            log(f"  [{rating}/10] {chat['title'][:50]}")

        await asyncio.sleep(random.uniform(0.5, 1.5))

    log(f"=== ОЦЕНКА ЗАВЕРШЕНА: {len(rated)} чатов ===")

    rated.sort(key=lambda x: (x["rating"], x["members"]), reverse=True)

    log("=== ЭТАП 5: СОХРАНЕНИЕ В БД ===")

    saved = 0
    for chat in rated:
        await db.save_chat(
            chat_id=chat.get("id") or chat["username"],
            title=chat["title"],
            username=chat["username"],
            type_="ai_found",
            members=chat["members"],
        )
        saved += 1

    await client.disconnect()

    log("")
    log("=" * 60)
    log(f"ТОП-20 БЕЛОРУССКИХ ЧАТОВ (из {len(rated)}):")
    log("=" * 60)
    for i, chat in enumerate(rated[:20], 1):
        log(f"{i:2}. [{chat['rating']}/10] {chat['title'][:45]:45} @{chat['username']:25} — {chat['members']} уч.")

    log("=" * 60)
    log(f"СОХРАНЕНО: {saved} белорусских чатов")
    log("Открой /chats чтобы увидеть все")
    log("=" * 60)

    return rated


async def ai_rate_and_add_to_settings():
    """Автопоиск + оценка + добавление топ-чатов в target_chats"""
    rated = await auto_search_and_rate()
    if not rated:
        return

    # ВСЕ белорусские чаты с рейтингом >= 5 (было 7 — слишком строго)
    good_chats = [c for c in rated if c["rating"] >= 5 and c["username"]]

    cfg = await db.get_all_settings()
    existing = cfg.get("target_chats", "").split("\n")
    existing = [c.strip() for c in existing if c.strip()]

    new_chats = []
    for chat in good_chats:
        if chat["username"] not in existing:
            new_chats.append(chat["username"])

    if new_chats:
        updated = existing + new_chats
        await db.set_setting("target_chats", "\n".join([c for c in updated if c.strip()]))
        log(f"✅ Добавлено {len(new_chats)} белорусских чатов в target_chats")
    else:
        log("Новых чатов не найдено")