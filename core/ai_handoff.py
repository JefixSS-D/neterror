"""Per-account AI conversation ("ИИ-переписка") settings + actions.

The owner configures each Telegram account in the exe tab "💬 ИИ-переписка":
an intro text (sent to people, optionally together with an image) and a
prompt that makes the AI continue the conversation with people and hand
interested ones over to the handler. The exact handoff scenario is being
refined with the owner — settings, image storage, the first send and reply
generation are already wired here; the auto-reply loop plugs into this
module once the final scenario is described.

Config lives in the shared `settings` table under key
`aichat_cfg_<account_id>` as one JSON blob, so a save is a single
undoable `set_setting` action (see core/ai_assistant.py).
"""
from __future__ import annotations

import json
import logging
import uuid
from pathlib import Path

import aiosqlite

from config import DB_PATH, MEDIA_DIR
from core import store
from core.default_prompt import DEFAULT_HANDOFF_PROMPT

log = logging.getLogger("net_error_bot")

MAX_TEXT_CHARS = 4000
MAX_PROMPT_CHARS = 8000
MAX_IMAGE_BYTES = 10 * 1024 * 1024
IMAGE_EXTS = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
              ".webp": "image/webp", ".gif": "image/gif"}


def cfg_key(account_id: int) -> str:
    return f"aichat_cfg_{int(account_id)}"


def _fill_prompt(prompt: str, cfg: dict) -> str:
    handler = (cfg.get("handler") or "").strip() or "обработчику (указан в настройках аккаунта)"
    text = (cfg.get("text") or "").strip() or "(текст первого сообщения ещё не задан)"
    return (prompt or "").replace("__HANDLER__", handler).replace("__TEXT__", text)


def default_config(handler: str = "") -> dict:
    return {
        "enabled": False,
        "handler": handler or "",
        "text": "",
        "image": "",
        "image_name": "",
        "prompt": DEFAULT_HANDOFF_PROMPT,
    }


def image_dir(account_id: int) -> Path:
    return Path(MEDIA_DIR) / "aichat" / f"acc{int(account_id)}"


def resolve_image(rel: str) -> Path | None:
    """Resolve a stored image reference safely inside MEDIA_DIR/aichat."""
    rel = str(rel or "").strip()
    if not rel:
        return None
    base = (Path(MEDIA_DIR) / "aichat").resolve()
    cand = (base / rel).resolve()
    try:
        cand.relative_to(base)
    except ValueError:
        return None
    return cand


def validate_config(raw: dict) -> tuple[dict, str]:
    """Normalize user-supplied config; returns (cfg, error_or_empty)."""
    if not isinstance(raw, dict):
        return {}, "Настройки должны быть объектом"
    handler = str(raw.get("handler") or "").strip()
    handler = handler.split()[0] if handler.split() else ""
    if len(handler) > 100:
        return {}, "Юзернейм обработчика слишком длинный"
    text = str(raw.get("text") or "").strip()[:MAX_TEXT_CHARS]
    prompt = str(raw.get("prompt") or "").strip()[:MAX_PROMPT_CHARS]
    image = str(raw.get("image") or "").strip()
    if image and resolve_image(image) is None:
        return {}, "Некорректная картинка в настройках"
    cfg = {
        "enabled": bool(raw.get("enabled")),
        "handler": handler,
        "text": text,
        "image": image,
        "image_name": str(raw.get("image_name") or "")[:200],
        "prompt": prompt or DEFAULT_HANDOFF_PROMPT,
    }
    # Show the prompt with the handler/text already filled in, so the
    # owner edits exactly what the AI will read.
    cfg["prompt"] = _fill_prompt(cfg["prompt"], cfg)
    return cfg, ""


async def get_config(account_id: int) -> dict:
    """Stored config for the account, merged over sane defaults."""
    handler = await store.get_setting("handler_username")
    cfg = default_config(handler)
    raw = await store.get_setting(cfg_key(account_id))
    if raw:
        try:
            stored = json.loads(raw)
            if isinstance(stored, dict):
                clean, err = validate_config(stored)
                if not err:
                    cfg.update(clean)
                else:
                    log.warning("bad stored aichat cfg for %s: %s", account_id, err)
        except Exception:
            log.exception("cannot parse aichat cfg for account %s", account_id)
    cfg["prompt"] = _fill_prompt(cfg["prompt"], cfg)
    return cfg


async def account_exists(account_id: int) -> bool:
    try:
        async with aiosqlite.connect(DB_PATH) as db:
            cur = await db.execute("SELECT id FROM accounts WHERE id=?", (int(account_id),))
            return await cur.fetchone() is not None
    except Exception:
        return False


def save_image_bytes(account_id: int, filename: str, data: bytes) -> tuple[str, str, str]:
    """Save an uploaded image; returns (relative_path, display_name, error)."""
    ext = Path(str(filename or "")).suffix.lower()
    if ext not in IMAGE_EXTS:
        return "", "", "Картинка должна быть .jpg, .jpeg, .png, .webp или .gif"
    if not data:
        return "", "", "Пустой файл картинки"
    if len(data) > MAX_IMAGE_BYTES:
        return "", "", "Картинка больше 10 МБ — сожми или выбери поменьше"
    d = image_dir(account_id)
    d.mkdir(parents=True, exist_ok=True)
    name = uuid.uuid4().hex[:12] + ext
    (d / name).write_bytes(data)
    return f"acc{int(account_id)}/{name}", Path(str(filename)).name, ""


def build_system(cfg: dict) -> str:
    """The handoff prompt wired into the global AI system prompt."""
    prompt = _fill_prompt(cfg.get("prompt") or DEFAULT_HANDOFF_PROMPT, cfg)
    # A hand-written prompt may not mention the handler/intro text at all —
    # always make sure the conversation context reaches the AI.
    extra_ctx = []
    handler = (cfg.get("handler") or "").strip()
    if handler and handler not in prompt:
        extra_ctx.append(f"Обработчик, к которому вести заинтересованных: {handler}")
    text = (cfg.get("text") or "").strip()
    if text and text not in prompt:
        extra_ctx.append(f"Первое сообщение человеку (уже отправлено от этого аккаунта): {text}")
    ctx = ("\n\nДополнительно по аккаунту:\n" + "\n".join(extra_ctx)) if extra_ctx else ""
    return (
        prompt
        + ctx
        + "\n\nВАЖНО: ты сейчас НЕ ассистент панели, а собеседник в личном чате. "
          "Верни ТОЛЬКО JSON вида {\"reply\": \"<текст для собеседника>\", \"action\": \"none\", \"args\": {}}."
    )


async def generate_reply(account_id: int, incoming_text: str, history: list | None = None) -> dict:
    """Ask the AI what it would answer to this incoming message."""
    incoming = str(incoming_text or "").strip()
    if not incoming:
        return {"ok": False, "error": "Впиши сообщение человека для проверки"}
    cfg = await get_config(account_id)
    from core.cloudflare_ai import ask_ai

    res = await ask_ai(incoming[:4000], history or [], extra_system=build_system(cfg))
    reply = str(res.get("reply") or "").strip()
    if reply.startswith("❌"):
        return {"ok": False, "error": reply}
    if not reply:
        return {"ok": False, "error": "ИИ вернул пустой ответ — проверь настройки Cloudflare («⚙️ Настройки» → ИИ)"}
    return {"ok": True, "reply": reply, "config_missing_text": not bool(cfg.get("text"))}


async def send_intro(account_id: int, target: str) -> dict:
    """Send the configured intro text (+image if set) from the account.

    Never raises — every failure comes back as a readable Russian error.
    """
    target = str(target or "").strip()
    if not target:
        return {"ok": False, "error": "Укажи, кому отправить: @username или числовой ID"}
    from core.tg_accounts import _cfg  # friendly ValueError for missing api_id/hash

    try:
        async with aiosqlite.connect(DB_PATH) as db:
            db.row_factory = aiosqlite.Row
            cur = await db.execute("SELECT * FROM accounts WHERE id=?", (int(account_id),))
            acc = await cur.fetchone()
        if not acc:
            return {"ok": False, "error": "Аккаунт не найден — добавь его во вкладке «📱 TG-аккаунты»"}
        cfg = await get_config(account_id)
        if not cfg.get("text") and not cfg.get("image"):
            return {"ok": False, "error": "Сначала впиши текст (и/или выбери картинку) и сохрани настройки аккаунта"}
        image_path: Path | None = None
        if cfg.get("image"):
            image_path = resolve_image(cfg["image"])
            if image_path is None or not image_path.is_file():
                return {"ok": False, "error": "Картинка из настроек не найдена на сервере — выбери её заново и сохрани"}
        try:
            api_id, api_hash = await _cfg()
        except ValueError as e:
            return {"ok": False, "error": str(e)}

        from telethon import TelegramClient
        from telethon.errors import FloodWaitError

        from core.paths import resolve_session_path

        text = cfg.get("text") or ""
        from core import proxies as _proxies
        try:
            _kw = await _proxies.client_kwargs_for_account(int(acc["id"]))
        except _proxies.ProxyRequiredError as e:
            return {"ok": False, "error": str(e)}
        client = TelegramClient(resolve_session_path(acc["session_file"]), api_id, api_hash, **_kw)
        try:
            await client.connect()
            if not await client.is_user_authorized():
                return {"ok": False, "error": "Сессия аккаунта не авторизована (разлогинена). "
                                                "Зайди в аккаунт заново во вкладке «📱 TG-аккаунты»."}
            entity_ref: object = int(target) if target.lstrip("-").isdigit() else target
            entity = await client.get_entity(entity_ref)
            if image_path is not None:
                if text and len(text) <= 1000:
                    await client.send_file(entity, str(image_path), caption=text)
                elif text:
                    # Telegram caption cap is 1024 chars: file first, text after.
                    await client.send_file(entity, str(image_path))
                    await client.send_message(entity, text)
                else:
                    await client.send_file(entity, str(image_path))
            else:
                await client.send_message(entity, text)
        except FloodWaitError as e:
            return {"ok": False, "error": f"Telegram просит подождать {e.seconds} сек (FloodWait) — лимит отправок"}
        finally:
            try:
                await client.disconnect()
            except Exception:
                pass

        try:
            import database as legacy_db

            await legacy_db.log_send(int(account_id), target, text or "[картинка]", "ok")
        except Exception:
            pass
        kind = "текст+картинка" if image_path is not None else "текст"
        return {"ok": True, "reply": f"✅ Отправлено ({kind}) от аккаунта #{int(account_id)} пользователю {target}"}
    except Exception as e:  # noqa: BLE001 - surfaced to the GUI, never a bare 500
        log.exception("aichat send_intro failed")
        return {"ok": False, "error": f"Не удалось отправить: {type(e).__name__}: {str(e)[:250]}"}
