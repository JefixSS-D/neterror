"""Telegram control bot with founder/admin tabs and instant permission sync.

Pure httpx Bot API long-polling — no extra framework dependencies.
"""
from __future__ import annotations

import asyncio
import threading

import httpx

from core import store
from core.ai_assistant import handle_message, run_action, undo_action
from core.ai_message import generate_variants
from core.default_prompt import DEFAULT_SYSTEM_PROMPT
from core.updater import check_update

API = "https://api.telegram.org/bot{token}/{method}"


class TGBot:
    def __init__(self, token: str):
        self.token = token
        self.offset = 0
        self.running = True
        self.client = httpx.AsyncClient(timeout=40.0)
        self.context: dict[int, str] = {}  # chat_id -> pending action (prompt_edit, ai_message)

    def stop(self):
        self.running = False

    async def call(self, method: str, **payload):
        try:
            r = await self.client.post(API.format(token=self.token, method=method), json=payload)
            return r.json()
        except Exception as e:
            print(f"[tgbot] {method}: {e}")
            return {}

    async def send(self, chat_id: int, text: str, keyboard: list | None = None):
        data = {"chat_id": chat_id, "text": text[:4000]}
        if keyboard:
            data["reply_markup"] = {"inline_keyboard": keyboard}
        return await self.call("sendMessage", **data)

    async def answer_cb(self, cb_id: str, text: str = ""):
        await self.call("answerCallbackQuery", callback_query_id=cb_id, text=text[:200])

    async def user_for_chat(self, chat_id: int) -> dict | None:
        async with store.conn() as db:
            cur = await db.execute("SELECT * FROM panel_users WHERE tg_id=? AND enabled=1", (chat_id,))
            row = await cur.fetchone()
            return dict(row) if row else None

    def menu(self, perms: dict) -> list:
        rows = [
            [{"text": "📊 Статус", "callback_data": "m:stats"},
             {"text": "✍️ ИИ-сообщение", "callback_data": "m:genmsg"},
             {"text": "♻️ Проверка обновлений", "callback_data": "m:update"}],
            [{"text": "🤖 ИИ-ассистент", "callback_data": "m:ai"},
             {"text": "↩️ Откатить последнее", "callback_data": "m:undo"} if perms.get("ai_undo")
             else {"text": "🔒 Откат недоступен", "callback_data": "m:no"}],
        ]
        if perms.get("users_manage") or perms.get("prompt_edit") or perms.get("ai_undo") or perms.get("bot_manage"):
            admin_row = []
            if perms.get("users_manage"):
                admin_row.append({"text": "👑 Админка / Юзеры", "callback_data": "a:users"})
            if perms.get("bot_manage"):
                admin_row.append({"text": "🤖 TG-бот", "callback_data": "a:bot"})
            if perms.get("prompt_edit"):
                admin_row.append({"text": "📝 Промпт ИИ", "callback_data": "a:prompt"})
            if perms.get("ai_undo"):
                admin_row.append({"text": "📜 История откатов", "callback_data": "a:actions"})
            if admin_row:
                rows.append(admin_row)
        return rows

    async def handle_text(self, chat_id: int, text: str):
        user = await self.user_for_chat(chat_id)
        if not text.startswith("/"):
            if not user:
                await self.send(chat_id, "🔐 Сначала: /login логин пароль")
                return
            perms = await store.effective_permissions(user)
            if self.context.get(chat_id) == "prompt_edit":
                self.context.pop(chat_id, None)
                res = await run_action(user, perms, "set_prompt", {"prompt": text}, "Промпт из Telegram")
                await self.send(chat_id, res["reply"], self.menu(perms))
                return
            if self.context.get(chat_id) == "ai_message":
                self.context.pop(chat_id, None)
                variants = await generate_variants(text, 3)
                await self.send(chat_id, "✨ Варианты:\n\n" + "\n---\n".join(variants), self.menu(perms))
                return
            res = await handle_message(user, perms, text)
            await self.send(chat_id, str(res["reply"])[:3900], self.menu(perms))
            return

        parts = text.strip().split(maxsplit=2)
        cmd = parts[0].split("@")[0].lower()
        if cmd == "/start":
            await self.send(chat_id,
                "🤖 <b>net_error_bot</b>\n"
                "Вход: <code>/login логин пароль</code>\n"
                "Затем управляй кнопками или просто напиши запрос ИИ-ассистенту.",
                [[{"text": "📊 Статус", "callback_data": "m:stats"}]])
        elif cmd == "/login":
            if len(parts) < 3:
                await self.send(chat_id, "Использование: /login логин пароль")
                return
            u = await store.get_user_by_login(parts[1])
            from core.security import verify_password
            if not u or not u["enabled"] or not verify_password(parts[2], u["password_hash"]):
                await self.send(chat_id, "❌ Неверный логин или пароль")
                return
            await store.update_user(u["id"], tg_id=chat_id)
            await store.audit(u["id"], "tg_login", f"Привязка Telegram {chat_id}")
            perms = await store.effective_permissions(u)
            await self.send(chat_id, f"✅ Добро пожаловать, {u['login']} ({u['role']})", self.menu(perms))
        elif cmd == "/logout":
            async with store.conn() as db:
                await db.execute("UPDATE panel_users SET tg_id=NULL WHERE tg_id=?", (chat_id,))
                await db.commit()
            self.context.pop(chat_id, None)
            await self.send(chat_id, "Вы вышли")
        elif cmd == "/menu":
            u = await self.user_for_chat(chat_id)
            await self.send(chat_id, "Меню:", self.menu(await store.effective_permissions(u)) if u else None)
        elif cmd == "/undo":
            await self.do_undo(chat_id, 0)
        else:
            await self.send(chat_id, "Неизвестная команда. /menu — меню")

    async def do_undo(self, chat_id: int, action_id: int):
        u = await self.user_for_chat(chat_id)
        if not u:
            return await self.send(chat_id, "🔐 /login логин пароль")
        perms = await store.effective_permissions(u)
        if not perms.get("ai_undo"):
            return await self.send(chat_id, "❌ Откат отключён")
        res = await undo_action(u["id"], action_id)
        await self.send(chat_id, res["reply"], self.menu(perms))

    async def handle_callback(self, chat_id: int, cb_id: str, data: str):
        await self.answer_cb(cb_id)
        u = await self.user_for_chat(chat_id)
        if not u:
            return await self.send(chat_id, "🔐 /login логин пароль")
        perms = await store.effective_permissions(u)
        if data == "m:no":
            return
        if data == "m:stats":
            res = await run_action(u, perms, "stats", {})
            return await self.send(chat_id, res["reply"], self.menu(perms))
        if data == "m:genmsg":
            if not perms.get("ai_message"):
                return await self.send(chat_id, "❌ Доступ отключён")
            self.context[chat_id] = "ai_message"
            return await self.send(chat_id, "Пришли текст или смысл рассылки — сделаю 3 читаемых варианта с заменой символов.")
        if data == "m:update":
            info = await check_update(force=True)
            txt = (f"📦 Текущая: {info['current']} · Последняя: {info['latest']}\n"
                   f"{'✅ Актуально' if not info.get('update_available') else '⬇️ Доступно обновление'}\n"
                   f"{info.get('exe_url') or info.get('release_url', '')}\n{info.get('notes', '')[:600]}")
            return await self.send(chat_id, txt, self.menu(perms))
        if data == "m:ai":
            return await self.send(chat_id, "Напиши команду или вопрос ассистенту (можно «откати #ID»).")
        if data == "m:undo":
            return await self.do_undo(chat_id, 0)
        if data == "a:actions":
            res = await run_action(u, perms, "list_actions", {})
            return await self.send(chat_id, res["reply"], self.menu(perms))
        if data == "a:prompt":
            if not perms.get("prompt_edit"):
                return await self.send(chat_id, "❌ Право отключено")
            prompt = await store.get_setting("ai_system_prompt", DEFAULT_SYSTEM_PROMPT)
            self.context[chat_id] = "prompt_edit"
            return await self.send(chat_id, "Текущий промпт:\n<code>" + prompt[:2000] + "</code>\n\nПришли НОВЫЙ промпт целиком:")
        if data == "a:users":
            if not perms.get("users_manage"):
                return await self.send(chat_id, "❌ Только основатель")
            users = await store.list_users()
            lines = [f"#{x['id']} <b>{x['login']}</b> [{x['role']}] {'✅' if x['enabled'] else '⛔'} HWID: {x['hwid'] or '—'}" for x in users]
            kb = [[{"text": f"{'⛔' if x['enabled'] else '✅'} {x['login']}", "callback_data": f"u:toggle:{x['id']}"}] for x in users if x["role"] != "founder"]
            return await self.send(chat_id, "👥 Пользователи:\n" + "\n".join(lines), kb + [[{"text": "« Меню", "callback_data": "m:stats"}]])
        if data == "a:bot":
            if not perms.get("bot_manage"):
                return await self.send(chat_id, "❌ Только основатель")
            from core.bot_manager import bot_status
            st = await bot_status()
            txt = (f"🤖 <b>Управление TG-ботом</b>\n"
                   f"Токен: {st['token_masked'] or 'не задан'}\n"
                   f"Бот: {st['username'] or '—'}\n"
                   f"Статус: {'✅ жив' if st['health'].get('ok') else '⛔ ' + st['health'].get('error','—')}\n"
                   f"Автозамена при блоке: {'ВКЛ' if st['auto_replace'] else 'ВЫКЛ'}")
            kb = [[{"text": "➕ Новый бот через BotFather", "callback_data": "b:create"},
                   {"text": f"♻️ Автозамена: {'ВЫКЛ' if st['auto_replace'] else 'ВКЛ'}", "callback_data": "b:auto"}]]
            return await self.send(chat_id, txt, kb)
        if data == "b:create":
            if not perms.get("bot_manage"):
                return await self.send(chat_id, "❌ Только основатель")
            await self.send(chat_id, "⏳ Спрашиваю у @BotFather новый бот через добавленный аккаунт…")
            from core.bot_manager import create_bot_via_botfather
            res = await create_bot_via_botfather()
            return await self.send(chat_id, res.get("reply") or res.get("error", ""), self.menu(perms))
        if data == "b:auto":
            if not perms.get("bot_manage"):
                return await self.send(chat_id, "❌ Только основатель")
            cur = (await store.get_setting("bot_auto_replace", "1")) == "1"
            await store.set_setting("bot_auto_replace", "0" if cur else "1")
            return await self.send(chat_id, f"✅ Автозамена бота: {'ВЫКЛ' if cur else 'ВКЛ'}")
        if data.startswith("u:toggle:"):
            uid = int(data.split(":")[2])
            target = await store.get_user(uid)
            if not target:
                return
            res = await run_action(u, perms, "update_user",
                                   {"login": target["login"], "enabled": not target["enabled"]},
                                   "Переключатель пользователя в TG")
            return await self.send(chat_id, res["reply"], self.menu(perms))

    async def loop(self):
        print("[tgbot] запущен")
        while self.running:
            try:
                r = await self.call("getUpdates", offset=self.offset, timeout=25, allowed_updates=["message", "callback_query"])
                for upd in r.get("result", []):
                    self.offset = max(self.offset, upd["update_id"] + 1)
                    if "message" in upd:
                        m = upd["message"]
                        if m.get("text"):
                            await self.handle_text(m["chat"]["id"], m["text"])
                    elif "callback_query" in upd:
                        cq = upd["callback_query"]
                        await self.handle_callback(cq["from"]["id"], cq["id"], cq.get("data", ""))
            except Exception as e:
                print(f"[tgbot] loop: {e}")
                await asyncio.sleep(3)


def start_bot_background(token: str):
    bot = TGBot(token)

    def runner():
        asyncio.run(bot.loop())

    threading.Thread(target=runner, daemon=True, name="neterror-tgbot").start()
