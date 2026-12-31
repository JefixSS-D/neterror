import aiosqlite
from config import DB_PATH

async def init_db():
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("PRAGMA journal_mode=WAL")
        await db.executescript("""
        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT
        );

        CREATE TABLE IF NOT EXISTS chats (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chat_id TEXT UNIQUE,
            title TEXT,
            username TEXT,
            type TEXT,
            members_count INTEGER DEFAULT 0,
            parsed BOOLEAN DEFAULT 0,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT UNIQUE,
            username TEXT,
            first_name TEXT,
            last_name TEXT,
            source_chat TEXT,
            sent BOOLEAN DEFAULT 0,
            sent_at TEXT,
            status TEXT DEFAULT 'new',
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS accounts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            phone TEXT UNIQUE,
            session_file TEXT,
            status TEXT DEFAULT 'active',
            sent_today INTEGER DEFAULT 0,
            last_sent_at TEXT,
            spam_block_until TEXT,
            spam_status TEXT DEFAULT 'unknown',
            direct_ip_risk INTEGER DEFAULT 0,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS templates (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            text TEXT,
            active BOOLEAN DEFAULT 1,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS campaigns (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT,
            handler_username TEXT,
            account_ids TEXT,
            template_ids TEXT,
            status TEXT DEFAULT 'paused',
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            translit INTEGER DEFAULT 0
        );

        CREATE TABLE IF NOT EXISTS logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            account_id INTEGER,
            user_id TEXT,
            message TEXT,
            status TEXT,
            error TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS incoming (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT,
            username TEXT,
            message TEXT,
            campaign_id INTEGER,
            status TEXT DEFAULT 'new',
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS warmup (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            account_id INTEGER UNIQUE,
            day INTEGER DEFAULT 1,
            actions_today INTEGER DEFAULT 0,
            last_action_at TEXT,
            last_full_warmup_date TEXT,
            status TEXT DEFAULT 'cold',
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS warmup_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            account_id INTEGER,
            action TEXT,
            target TEXT,
            status TEXT,
            error TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS warmup_screens (
            account_id INTEGER PRIMARY KEY,
            state TEXT NOT NULL DEFAULT '{}',
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
        """)
        cur = await db.execute("PRAGMA table_info(accounts)")
        cols = {r[1] for r in await cur.fetchall()}
        if "sent_date" not in cols:
            await db.execute("ALTER TABLE accounts ADD COLUMN sent_date TEXT DEFAULT CURRENT_DATE")
        if "direct_ip_risk" not in cols:
            await db.execute("ALTER TABLE accounts ADD COLUMN direct_ip_risk INTEGER DEFAULT 0")
            # Backfill once: accounts that already have a session but never had
            # a proxy almost certainly entered Telegram from the home IP.
            try:
                cur2 = await db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='proxies'")
                if await cur2.fetchone():
                    await db.execute("""
                        UPDATE accounts SET direct_ip_risk=1
                        WHERE session_file IS NOT NULL AND session_file<>''
                          AND id NOT IN (SELECT account_id FROM proxies WHERE account_id IS NOT NULL)
                    """)
            except Exception:
                pass
        await db.commit()


async def reset_daily_counters():
    """Сброс дневных лимитов аккаунтов при смене суток."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """UPDATE accounts SET sent_today=0, sent_date=CURRENT_DATE
               WHERE sent_date IS NULL OR sent_date < CURRENT_DATE"""
        )
        await db.commit()

# ===== НАСТРОЙКИ =====
async def get_setting(key, default=None):
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT value FROM settings WHERE key=?", (key,))
        row = await cur.fetchone()
        return row[0] if row else default

async def set_setting(key, value):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
        INSERT INTO settings (key, value) VALUES (?, ?)
        ON CONFLICT(key) DO UPDATE SET value=excluded.value
        """, (key, value))
        await db.commit()

async def get_all_settings():
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT key, value FROM settings")
        return dict(await cur.fetchall())

# ===== ЧАТЫ =====
async def save_chat(chat_id, title, username=None, type_=None, members=0):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
        INSERT OR IGNORE INTO chats (chat_id, title, username, type, members_count)
        VALUES (?, ?, ?, ?, ?)
        """, (str(chat_id), title, username, type_, members))
        await db.commit()

async def get_chats():
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT * FROM chats")
        return await cur.fetchall()

async def mark_chat_parsed(chat_id):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("UPDATE chats SET parsed=1 WHERE chat_id=?", (str(chat_id),))
        await db.commit()

# ===== ЮЗЕРЫ =====
async def save_user(user_id, username, first_name, last_name, source_chat):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
        INSERT OR IGNORE INTO users (user_id, username, first_name, last_name, source_chat)
        VALUES (?, ?, ?, ?, ?)
        """, (str(user_id), username, first_name, last_name, source_chat))
        await db.commit()

async def get_unsent_users(limit=100):
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("""
        SELECT * FROM users WHERE sent=0 AND username IS NOT NULL LIMIT ?
        """, (limit,))
        return await cur.fetchall()

async def get_unsent_users_page(offset=0, limit=500):
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("""
        SELECT * FROM users WHERE sent=0 AND username IS NOT NULL
        LIMIT ? OFFSET ?
        """, (limit, offset))
        return await cur.fetchall()

async def count_users():
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT COUNT(*) FROM users WHERE sent=0 AND username IS NOT NULL")
        row = await cur.fetchone()
        return row[0] if row else 0

async def search_users_page(query, offset=0, limit=500):
    q = f"%{query.lower()}%"
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("""
            SELECT * FROM users
            WHERE LOWER(username) LIKE ?
               OR LOWER(first_name) LIKE ?
               OR LOWER(last_name) LIKE ?
               OR LOWER(source_chat) LIKE ?
            ORDER BY id DESC
            LIMIT ? OFFSET ?
        """, (q, q, q, q, limit, offset))
        return await cur.fetchall()

async def count_search_users(query):
    q = f"%{query.lower()}%"
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("""
            SELECT COUNT(*) FROM users
            WHERE LOWER(username) LIKE ?
               OR LOWER(first_name) LIKE ?
               OR LOWER(last_name) LIKE ?
               OR LOWER(source_chat) LIKE ?
        """, (q, q, q, q))
        row = await cur.fetchone()
        return row[0] if row else 0

async def mark_sent(user_id):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
        UPDATE users SET sent=1, sent_at=CURRENT_TIMESTAMP WHERE user_id=?
        """, (str(user_id),))
        await db.commit()

# ===== АККАУНТЫ =====
async def save_account(phone, session_file):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
        INSERT OR IGNORE INTO accounts (phone, session_file) VALUES (?, ?)
        """, (phone, session_file))
        await db.commit()

async def get_all_accounts():
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT * FROM accounts ORDER BY id DESC")
        return await cur.fetchall()

async def get_active_account():
    await reset_daily_counters()
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("""
        SELECT * FROM accounts
        WHERE status='active'
          AND sent_today < 30
          AND (spam_status IS NULL OR spam_status='clean' OR spam_status='unknown')
          AND (spam_block_until IS NULL OR spam_block_until < DATE('now'))
        ORDER BY sent_today ASC LIMIT 1
        """)
        return await cur.fetchone()

async def get_active_accounts():
    await reset_daily_counters()
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("""
        SELECT * FROM accounts
        WHERE status='active'
          AND spam_status != 'banned'
          AND (spam_block_until IS NULL OR spam_block_until < DATE('now'))
        ORDER BY sent_today ASC
        """)
        return await cur.fetchall()

async def inc_sent_today(account_id):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
        UPDATE accounts SET sent_today = sent_today + 1, last_sent_at=CURRENT_TIMESTAMP,
               sent_date=CURRENT_DATE
        WHERE id=?
        """, (account_id,))
        await db.commit()

async def set_spam_status(account_id, status, until=None):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
        UPDATE accounts SET spam_status=?, spam_block_until=? WHERE id=?
        """, (status, until, account_id))
        await db.commit()

# ===== ШАБЛОНЫ =====
async def save_template(text):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("INSERT INTO templates (text) VALUES (?)", (text,))
        await db.commit()

async def get_templates(active_only=True):
    async with aiosqlite.connect(DB_PATH) as db:
        q = "SELECT * FROM templates"
        if active_only:
            q += " WHERE active=1"
        cur = await db.execute(q)
        return await cur.fetchall()

# ===== КАМПАНИИ =====
async def save_campaign(name, handler, account_ids, template_ids, translit=0):
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("""
        INSERT INTO campaigns (name, handler_username, account_ids, template_ids, translit)
        VALUES (?, ?, ?, ?, ?)
        """, (name, handler, account_ids, template_ids, 1 if translit else 0))
        await db.commit()
        return cur.lastrowid

async def get_account_by_id(account_id):
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT * FROM accounts WHERE id=?", (account_id,))
        return await cur.fetchone()


async def get_campaign(campaign_id):
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT * FROM campaigns WHERE id=?", (campaign_id,))
        return await cur.fetchone()

async def set_campaign_status(campaign_id, status):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("UPDATE campaigns SET status=? WHERE id=?", (status, campaign_id))
        await db.commit()

# ===== ЛОГИ =====
async def log_send(account_id, user_id, message, status, error=None):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
        INSERT INTO logs (account_id, user_id, message, status, error)
        VALUES (?, ?, ?, ?, ?)
        """, (account_id, str(user_id), message, status, error))
        await db.commit()

async def get_logs(limit=200):
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT * FROM logs ORDER BY id DESC LIMIT ?", (limit,))
        return await cur.fetchall()

# ===== ВХОДЯЩИЕ =====
async def save_incoming(user_id, username, message, campaign_id=None):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
        INSERT INTO incoming (user_id, username, message, campaign_id)
        VALUES (?, ?, ?, ?)
        """, (str(user_id), username, message, campaign_id))
        await db.commit()

async def get_incoming(limit=200):
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT * FROM incoming ORDER BY id DESC LIMIT ?", (limit,))
        return await cur.fetchall()

# ===== ПРОГРЕВ =====
async def get_warmup(account_id):
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT * FROM warmup WHERE account_id=?", (account_id,))
        return await cur.fetchone()

async def upsert_warmup(account_id, day=1, status="cold"):
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT id FROM warmup WHERE account_id=?", (account_id,))
        row = await cur.fetchone()
        if row:
            await db.execute("""
            UPDATE warmup SET day=?, status=?, last_action_at=CURRENT_TIMESTAMP
            WHERE account_id=?
            """, (day, status, account_id))
        else:
            await db.execute("""
            INSERT INTO warmup (account_id, day, status) VALUES (?, ?, ?)
            """, (account_id, day, status))
        await db.commit()

async def inc_warmup_action(account_id):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
        UPDATE warmup SET actions_today = actions_today + 1, last_action_at=CURRENT_TIMESTAMP
        WHERE account_id=?
        """, (account_id,))
        await db.commit()

async def set_warmup_day_completed(account_id):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
        UPDATE warmup SET last_full_warmup_date = DATE('now')
        WHERE account_id=?
        """, (account_id,))
        await db.commit()

async def get_all_warmups():
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT * FROM warmup ORDER BY id DESC")
        return await cur.fetchall()

# ===== ЛОГИ ПРОГРЕВА =====
async def log_warmup(account_id, action, target, status, error=None):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
        INSERT INTO warmup_logs (account_id, action, target, status, error)
        VALUES (?, ?, ?, ?, ?)
        """, (account_id, action, target, status, error))
        await db.commit()

async def save_warmup_screen(account_id, state: dict):
    """Persist the GUI phone screen-state for an account (last real chat survives restarts)."""
    import json

    payload = json.dumps(state or {}, ensure_ascii=False)
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
        INSERT INTO warmup_screens (account_id, state, updated_at)
        VALUES (?, ?, CURRENT_TIMESTAMP)
        ON CONFLICT(account_id) DO UPDATE SET state=excluded.state, updated_at=CURRENT_TIMESTAMP
        """, (int(account_id), payload))
        await db.commit()


async def load_warmup_screens() -> dict:
    """{account_id: screen_state_dict} for every account that has one stored."""
    import json

    out = {}
    try:
        async with aiosqlite.connect(DB_PATH) as db:
            cur = await db.execute("SELECT account_id, state FROM warmup_screens")
            for aid, state in await cur.fetchall():
                try:
                    out[int(aid)] = json.loads(state or "{}")
                except Exception:
                    pass
    except Exception:
        pass
    return out


async def get_warmup_logs(account_id=None, limit=500):
    async with aiosqlite.connect(DB_PATH) as db:
        if account_id:
            cur = await db.execute("""
            SELECT * FROM warmup_logs WHERE account_id=?
            ORDER BY id DESC LIMIT ?
            """, (account_id, limit))
        else:
            cur = await db.execute("""
            SELECT * FROM warmup_logs ORDER BY id DESC LIMIT ?
            """, (limit,))
        return await cur.fetchall()