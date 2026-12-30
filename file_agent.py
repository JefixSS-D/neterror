import os
import json
import shutil
import sqlite3
import time
import asyncio
from openai import OpenAI

PROJECT_ROOT = os.path.abspath(os.getcwd())
DB_PATH = "data.db"

FORBIDDEN_PATHS = [
    "C:\\Windows", "C:\\Program Files", "C:\\Program Files (x86)",
    "/etc", "/usr", "/bin", "/sbin", "/var",
]


def is_safe_path(path):
    abs_path = os.path.realpath(path if os.path.isabs(path) else os.path.join(PROJECT_ROOT, path))
    for forbidden in FORBIDDEN_PATHS:
        try:
            if os.path.commonpath([abs_path, os.path.realpath(forbidden)]) == os.path.realpath(forbidden):
                return False
        except ValueError:
            pass
    try:
        rel = os.path.relpath(abs_path, PROJECT_ROOT)
    except ValueError:
        return False
    if rel == os.curdir or rel.startswith(".." + os.sep) or os.path.isabs(rel):
        return False
    parts = rel.split(os.sep)
    if any(p in ("sessions", "runtime", ".git", "__pycache__") for p in parts):
        return False
    if abs_path in (os.path.realpath(os.path.join(PROJECT_ROOT, "data.db")),
                    os.path.realpath(os.path.join(PROJECT_ROOT, ".env"))):
        return False
    return True


def get_settings_sync():
    try:
        conn = sqlite3.connect(DB_PATH)
        cur = conn.cursor()
        cur.execute("SELECT key, value FROM settings")
        rows = cur.fetchall()
        conn.close()
        return dict(rows)
    except Exception as e:
        print(f"[settings] ошибка: {e}")
        return {}


# ===== ФАЙЛЫ =====
def file_list(directory="."):
    if not is_safe_path(directory):
        return "❌ Доступ запрещён"
    try:
        items = os.listdir(directory)
        return "\n".join(items) if items else "Папка пуста"
    except Exception as e:
        return f"❌ Ошибка: {e}"


def file_read(path):
    if not is_safe_path(path):
        return "❌ Доступ запрещён"
    try:
        with open(path, "r", encoding="utf-8") as f:
            return f.read()
    except Exception as e:
        return f"❌ Ошибка: {e}"


def file_write(path, content):
    if not is_safe_path(path):
        return "❌ Доступ запрещён"
    try:
        d = os.path.dirname(path)
        if d:
            os.makedirs(d, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(content)
        return f"✅ Файл записан: {path}"
    except Exception as e:
        return f"❌ Ошибка: {e}"


def file_append(path, content):
    if not is_safe_path(path):
        return "❌ Доступ запрещён"
    try:
        with open(path, "a", encoding="utf-8") as f:
            f.write(content)
        return f"✅ Добавлено в {path}"
    except Exception as e:
        return f"❌ Ошибка: {e}"


def file_delete(path):
    if not is_safe_path(path):
        return "❌ Доступ запрещён"
    try:
        if os.path.exists(path):
            os.remove(path)
            return f"✅ Удалено: {path}"
        return f"❌ Файл не найден: {path}"
    except Exception as e:
        return f"❌ Ошибка: {e}"


def file_rename(old_path, new_path):
    if not is_safe_path(old_path) or not is_safe_path(new_path):
        return "❌ Доступ запрещён"
    try:
        os.rename(old_path, new_path)
        return f"✅ Переименовано: {old_path} → {new_path}"
    except Exception as e:
        return f"❌ Ошибка: {e}"


def file_copy(src, dst):
    if not is_safe_path(src) or not is_safe_path(dst):
        return "❌ Доступ запрещён"
    try:
        shutil.copy(src, dst)
        return f"✅ Скопировано: {src} → {dst}"
    except Exception as e:
        return f"❌ Ошибка: {e}"


def dir_create(path):
    if not is_safe_path(path):
        return "❌ Доступ запрещён"
    try:
        os.makedirs(path, exist_ok=True)
        return f"✅ Папка создана: {path}"
    except Exception as e:
        return f"❌ Ошибка: {e}"


# ===== БД ЧАТЫ =====
def db_chats_list(filter_type=None):
    try:
        conn = sqlite3.connect(DB_PATH)
        cur = conn.cursor()
        if filter_type:
            cur.execute("SELECT id, title, username, type, members_count FROM chats WHERE type=?", (filter_type,))
        else:
            cur.execute("SELECT id, title, username, type, members_count FROM chats")
        rows = cur.fetchall()
        conn.close()
        if not rows:
            return "Чатов нет"
        result = f"Всего чатов: {len(rows)}\n\n"
        for r in rows:
            result += f"ID {r[0]} | {(r[1] or '')[:40]} | @{r[2]} | {r[3]} | {r[4]} уч.\n"
        return result
    except Exception as e:
        return f"❌ Ошибка: {e}"


def db_chats_delete_all():
    try:
        conn = sqlite3.connect(DB_PATH)
        cur = conn.cursor()
        cur.execute("SELECT COUNT(*) FROM chats")
        count = cur.fetchone()[0]
        cur.execute("DELETE FROM chats")
        conn.commit()
        conn.close()
        return f"✅ Удалено чатов: {count}"
    except Exception as e:
        return f"❌ Ошибка: {e}"


def db_chats_delete_type(chat_type):
    try:
        conn = sqlite3.connect(DB_PATH)
        cur = conn.cursor()
        cur.execute("SELECT COUNT(*) FROM chats WHERE type=?", (chat_type,))
        count = cur.fetchone()[0]
        cur.execute("DELETE FROM chats WHERE type=?", (chat_type,))
        conn.commit()
        conn.close()
        return f"✅ Удалено чатов типа '{chat_type}': {count}"
    except Exception as e:
        return f"❌ Ошибка: {e}"


def db_chats_delete_not_belarus():
    BELARUS = [
        "беларусь", "минск", "брест", "гомель", "гродно",
        "витебск", "могилёв", "могилев", "бобруйск", "барановичи",
        "борисов", "пинск", "мозырь", "солигорск", "жодино",
        "молодечно", "лида", "орша", "полоцк", "новополоцк",
        "речица", "светлогорск", "жлобин", "калинковичи",
        "рогачёв", "рогачев", "осиповичи", "пуховичи", "столбцы",
        "дзержинск", "фаниполь", "логойск", "березино",
        "червень", "смолевичи", "крупки", "лепель", "чашники",
        "новолукомль", "заславль", "колодищи", "боровляны",
        "кобрин", "берёза", "ивацевичи", "лунинец", "столин",
        "пружаны", "жабинка", "каменец", "малорита",
        "рб", "belarus", "🇧🇾",
    ]
    try:
        conn = sqlite3.connect(DB_PATH)
        cur = conn.cursor()
        cur.execute("SELECT id, title FROM chats")
        rows = cur.fetchall()
        to_delete = []
        for r in rows:
            title_lower = (r[1] or "").lower()
            if not any(kw in title_lower for kw in BELARUS):
                to_delete.append(r[0])
        for chat_id in to_delete:
            cur.execute("DELETE FROM chats WHERE id=?", (chat_id,))
        conn.commit()
        conn.close()
        return f"✅ Удалено не-белорусских чатов: {len(to_delete)}"
    except Exception as e:
        return f"❌ Ошибка: {e}"


# ===== БД ЮЗЕРЫ =====
def db_users_count():
    try:
        conn = sqlite3.connect(DB_PATH)
        cur = conn.cursor()
        cur.execute("SELECT COUNT(*) FROM users")
        total = cur.fetchone()[0]
        cur.execute("SELECT COUNT(*) FROM users WHERE sent=1")
        sent = cur.fetchone()[0]
        conn.close()
        return f"Всего юзеров: {total}\nОтправлено: {sent}\nОсталось: {total - sent}"
    except Exception as e:
        return f"❌ Ошибка: {e}"


def db_users_delete_all():
    try:
        conn = sqlite3.connect(DB_PATH)
        cur = conn.cursor()
        cur.execute("SELECT COUNT(*) FROM users")
        count = cur.fetchone()[0]
        cur.execute("DELETE FROM users")
        conn.commit()
        conn.close()
        return f"✅ Удалено юзеров: {count}"
    except Exception as e:
        return f"❌ Ошибка: {e}"


# ===== БД АККАУНТЫ (НОВОЕ) =====
def db_accounts_list():
    """Показать все аккаунты с их статусом"""
    try:
        conn = sqlite3.connect(DB_PATH)
        cur = conn.cursor()
        cur.execute("""
            SELECT a.id, a.phone, a.status, a.session_file,
                   a.sent_today, a.spam_status, a.spam_block_until,
                   COALESCE(w.day, 1) as day,
                   COALESCE(w.status, 'cold') as warm_status,
                   w.last_full_warmup_date
            FROM accounts a
            LEFT JOIN warmup w ON a.id = w.account_id
        """)
        rows = cur.fetchall()
        conn.close()
        if not rows:
            return "Аккаунтов нет"
        result = f"Всего аккаунтов: {len(rows)}\n\n"
        for r in rows:
            result += f"ID {r[0]} | {r[1]}\n"
            result += f"  Сессия: {r[3]}\n"
            result += f"  Статус: {r[2]}\n"
            result += f"  Спам: {r[5] or 'не проверен'}"
            if r[6]:
                result += f" (до {r[6]})"
            result += f"\n  Прогрев: день {r[7]}/7, {r[8]}\n"
            result += f"  Последний прогрев: {r[9] or 'никогда'}\n"
            result += f"  Отправлено сегодня: {r[4]}\n\n"
        return result
    except Exception as e:
        return f"❌ Ошибка: {e}"


def db_accounts_warmed():
    """Только прогретые аккаунты (день 7+)"""
    try:
        conn = sqlite3.connect(DB_PATH)
        cur = conn.cursor()
        cur.execute("""
            SELECT a.id, a.phone, a.status, w.day, w.status
            FROM accounts a
            JOIN warmup w ON a.id = w.account_id
            WHERE w.status = 'warmed' OR w.day >= 7
        """)
        rows = cur.fetchall()
        conn.close()
        if not rows:
            return "Нет прогретых аккаунтов"
        result = f"✅ Прогретых аккаунтов: {len(rows)}\n\n"
        for r in rows:
            result += f"ID {r[0]} | {r[1]} | день {r[3]}/7 | {r[4]}\n"
        return result
    except Exception as e:
        return f"❌ Ошибка: {e}"


def db_accounts_ready():
    """Аккаунты готовые к рассылке (без спам-блока)"""
    try:
        conn = sqlite3.connect(DB_PATH)
        cur = conn.cursor()
        cur.execute("""
            SELECT a.id, a.phone, a.status, a.sent_today,
                   a.spam_status, a.spam_block_until,
                   COALESCE(w.day, 1) as day
            FROM accounts a
            LEFT JOIN warmup w ON a.id = w.account_id
            WHERE a.status = 'active'
              AND (a.spam_status IS NULL OR a.spam_status = 'clean' OR a.spam_status = 'unknown')
              AND (a.spam_block_until IS NULL OR a.spam_block_until < DATE('now'))
        """)
        rows = cur.fetchall()
        conn.close()
        if not rows:
            return "Нет аккаунтов готовых к работе"
        result = f"✅ Готовы к рассылке: {len(rows)}\n\n"
        for r in rows:
            result += f"ID {r[0]} | {r[1]} | день прогрева {r[6]}/7 | отправлено сегодня: {r[3]}\n"
        return result
    except Exception as e:
        return f"❌ Ошибка: {e}"


def db_stats():
    try:
        conn = sqlite3.connect(DB_PATH)
        cur = conn.cursor()
        stats = {}
        for table in ["chats", "users", "accounts", "logs", "templates", "campaigns", "warmup"]:
            try:
                cur.execute(f"SELECT COUNT(*) FROM {table}")
                stats[table] = cur.fetchone()[0]
            except:
                stats[table] = "нет"
        conn.close()
        result = "📊 СТАТИСТИКА БД:\n\n"
        for k, v in stats.items():
            result += f"{k}: {v}\n"
        return result
    except Exception as e:
        return f"❌ Ошибка: {e}"


# ===== ОЦЕНКА ЧАТОВ =====
def ai_rate_chats_by_audience():
    try:
        conn = sqlite3.connect(DB_PATH)
        cur = conn.cursor()
        cur.execute("SELECT id, title, username, members_count FROM chats")
        rows = cur.fetchall()
        conn.close()

        if not rows:
            return "Чатов нет"

        settings = get_settings_sync()
        api_key = settings.get("groq_api_key", "")
        api_url = settings.get("groq_proxy_url", "https://kymaapi.com/v1")

        if not api_key:
            return "❌ API ключ не настроен"

        client = OpenAI(base_url=api_url, api_key=api_key, timeout=15.0)

        try:
            client.chat.completions.create(
                model="qwen-3.6-plus",
                messages=[{"role": "user", "content": "1"}],
                max_tokens=3,
            )
        except Exception as e:
            return f"❌ ИИ недоступен: {str(e)[:150]}"

        chats_list = "\n".join([f"{i+1}. {r[1]}" for i, r in enumerate(rows)])

        prompt = f"""Оцени Telegram-чаты по шкале 0-10 насколько в них много подростков 15-20 лет, которым интересен заработок.

Чаты:
{chats_list}

Ответь ТОЛЬКО числами от 0 до 10, по одному на строку, в том же порядке."""

        response = client.chat.completions.create(
            model="qwen-3.6-plus",
            messages=[{"role": "user", "content": prompt}],
            temperature=0.1,
            max_tokens=500,
        )
        result = response.choices[0].message.content.strip()

        ratings = []
        for line in result.split("\n"):
            line = line.strip()
            for ch in line:
                if ch.isdigit():
                    ratings.append(int(ch))
                    break

        combined = []
        for i, r in enumerate(rows):
            rating = ratings[i] if i < len(ratings) else 0
            combined.append((rating, r))
        combined.sort(key=lambda x: x[0], reverse=True)

        result_text = "📊 ОЦЕНКА ЧАТОВ (подростки 15-20, заработок):\n\n"
        for rating, r in combined[:30]:
            result_text += f"[{rating}/10] {(r[1] or '')[:50]} | @{r[2]} | {r[3]} уч.\n"
        return result_text
    except Exception as e:
        return f"❌ Ошибка: {e}"


# ===== РЕЕСТР =====
TOOLS = [
    {"type": "function", "function": {"name": "file_list", "description": "Список файлов", "parameters": {"type": "object", "properties": {"directory": {"type": "string", "default": "."}}}}},
    {"type": "function", "function": {"name": "file_read", "description": "Прочитать файл", "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}}},
    {"type": "function", "function": {"name": "file_write", "description": "Записать файл", "parameters": {"type": "object", "properties": {"path": {"type": "string"}, "content": {"type": "string"}}, "required": ["path", "content"]}}},
    {"type": "function", "function": {"name": "file_delete", "description": "Удалить файл", "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}}},
    {"type": "function", "function": {"name": "file_append", "description": "Добавить в конец", "parameters": {"type": "object", "properties": {"path": {"type": "string"}, "content": {"type": "string"}}, "required": ["path", "content"]}}},
    {"type": "function", "function": {"name": "file_rename", "description": "Переименовать", "parameters": {"type": "object", "properties": {"old_path": {"type": "string"}, "new_path": {"type": "string"}}, "required": ["old_path", "new_path"]}}},
    {"type": "function", "function": {"name": "file_copy", "description": "Скопировать", "parameters": {"type": "object", "properties": {"src": {"type": "string"}, "dst": {"type": "string"}}, "required": ["src", "dst"]}}},
    {"type": "function", "function": {"name": "dir_create", "description": "Создать папку", "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}}},
    {"type": "function", "function": {"name": "db_chats_list", "description": "Список чатов", "parameters": {"type": "object", "properties": {"filter_type": {"type": "string"}}}}},
    {"type": "function", "function": {"name": "db_chats_delete_all", "description": "Удалить все чаты"}},
    {"type": "function", "function": {"name": "db_chats_delete_type", "description": "Удалить чаты типа", "parameters": {"type": "object", "properties": {"chat_type": {"type": "string"}}, "required": ["chat_type"]}}},
    {"type": "function", "function": {"name": "db_chats_delete_not_belarus", "description": "Удалить не-белорусские чаты"}},
    {"type": "function", "function": {"name": "db_users_count", "description": "Сколько юзеров"}},
    {"type": "function", "function": {"name": "db_users_delete_all", "description": "Удалить всех юзеров"}},
    {"type": "function", "function": {"name": "db_accounts_list", "description": "Показать все аккаунты с их статусом, прогревом и спам-блоком"}},
    {"type": "function", "function": {"name": "db_accounts_warmed", "description": "Показать только прогретые аккаунты (день 7+)"}},
    {"type": "function", "function": {"name": "db_accounts_ready", "description": "Показать аккаунты готовые к рассылке (без спам-блока)"}},
    {"type": "function", "function": {"name": "db_stats", "description": "Статистика БД"}},
    {"type": "function", "function": {"name": "ai_rate_chats_by_audience", "description": "Оценить чаты по подросткам 15-20, заработок"}},
]

FUNCTIONS = {
    "file_list": file_list,
    "file_read": file_read,
    "file_write": file_write,
    "file_delete": file_delete,
    "file_append": file_append,
    "file_rename": file_rename,
    "file_copy": file_copy,
    "dir_create": dir_create,
    "db_chats_list": db_chats_list,
    "db_chats_delete_all": db_chats_delete_all,
    "db_chats_delete_type": db_chats_delete_type,
    "db_chats_delete_not_belarus": db_chats_delete_not_belarus,
    "db_users_count": db_users_count,
    "db_users_delete_all": db_users_delete_all,
    "db_accounts_list": db_accounts_list,
    "db_accounts_warmed": db_accounts_warmed,
    "db_accounts_ready": db_accounts_ready,
    "db_stats": db_stats,
    "ai_rate_chats_by_audience": ai_rate_chats_by_audience,
}


SYSTEM_PROMPT = """Ты — ассистент управления проектом net_error_bot.
Доступ: файлы проекта + БД data.db.

Умеешь:
- Файлы: list, read, write, delete, append, rename, copy, create dir
- Чаты: список, удалить все, удалить по типу, удалить не-белорусские
- Юзеры: количество, удалить всех
- Аккаунты: показать все, показать прогретые (день 7+), показать готовые к рассылке (без спам-блока)
- Статистика БД
- Оценивать чаты по аудитории

Если пользователь спрашивает про аккаунты, прогретые аккаунты, готовые к работе — используй:
- "все аккаунты" → db_accounts_list
- "прогретые" / "готовые" / "warmed" → db_accounts_warmed
- "готовые к рассылке" / "без спам-блока" → db_accounts_ready

Отвечай кратко."""


def process_message(user_message, history=None):
    settings = get_settings_sync()
    api_key = settings.get("groq_api_key", "")
    api_url = settings.get("groq_proxy_url", "https://kymaapi.com/v1")

    if not api_key:
        return "❌ API ключ не настроен"

    client = OpenAI(base_url=api_url, api_key=api_key, timeout=30.0)

    messages = [{"role": "system", "content": SYSTEM_PROMPT}]
    if history:
        messages.extend(history[-6:])
    messages.append({"role": "user", "content": user_message})

    try:
        response = client.chat.completions.create(
            model="qwen-3.6-plus",
            messages=messages,
            tools=TOOLS,
            tool_choice="auto",
            temperature=0.1,
            max_tokens=2000,
        )

        msg = response.choices[0].message
        actions_log = []

        if msg.tool_calls:
            messages.append(msg)
            for tool_call in msg.tool_calls:
                func_name = tool_call.function.name
                args = json.loads(tool_call.function.arguments) if tool_call.function.arguments else {}
                if func_name in FUNCTIONS:
                    result = FUNCTIONS[func_name](**args)
                    actions_log.append(f"🔧 {func_name}\n{result}")
                    messages.append({
                        "role": "tool",
                        "tool_call_id": tool_call.id,
                        "content": str(result),
                    })

            final = client.chat.completions.create(
                model="qwen-3.6-plus",
                messages=messages,
                temperature=0.1,
                max_tokens=1000,
            )
            final_text = final.choices[0].message.content or ""
            return "\n\n".join(actions_log) + "\n\n💬 " + final_text

        return msg.content or "—"

    except Exception as e:
        return f"❌ Ошибка ИИ: {str(e)[:300]}"