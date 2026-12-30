"""Cloudflare Workers AI client (fast, free-tier friendly).

Credentials and the system prompt live ONLY on the server DB / environment,
never in the Windows exe or in the repository.
"""
from __future__ import annotations

import json
import os
import re

import httpx

from core.default_prompt import DEFAULT_SYSTEM_PROMPT
from core.store import get_setting

DEFAULT_MODEL = "@cf/meta/llama-3.3-70b-instruct-fp8-fast"


async def ai_config() -> dict:
    return {
        "enabled": (await get_setting("cf_enabled", "1")) != "0",
        "account_id": os.environ.get("CF_ACCOUNT_ID", "") or await get_setting("cf_account_id"),
        "api_token": os.environ.get("CF_API_TOKEN", "") or await get_setting("cf_api_token"),
        "model": os.environ.get("CF_AI_MODEL", "") or await get_setting("cf_ai_model") or DEFAULT_MODEL,
        "system_prompt": await get_setting("ai_system_prompt", DEFAULT_SYSTEM_PROMPT),
    }


async def ai_ready() -> bool:
    cfg = await ai_config()
    return bool(cfg["enabled"] and cfg["account_id"] and cfg["api_token"])


def extract_json(text: str) -> dict:
    """Tolerate models that wrap JSON in prose or fences."""
    text = (text or "").strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.I | re.M)
    try:
        obj = json.loads(text)
        if isinstance(obj, dict):
            return obj
    except Exception:
        pass
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        try:
            obj = json.loads(text[start:end + 1])
            if isinstance(obj, dict):
                return obj
        except Exception:
            pass
    return {"reply": text[:800], "action": "none", "args": {}}


async def ask_ai(user_message: str, history: list[dict] | None = None,
                 extra_system: str = "") -> dict:
    """Call Cloudflare Workers AI and return parsed {reply, action, args}."""
    cfg = await ai_config()
    if not cfg["enabled"]:
        return {
            "reply": "❌ Cloudflare AI выключен в настройках («⚙️ Настройки» → ИИ → «ИИ включён»).",
            "action": "none", "args": {},
        }
    if not cfg["account_id"] or not cfg["api_token"]:
        return {
            "reply": "❌ Cloudflare AI ещё не настроен: задай CF_ACCOUNT_ID и CF_API_TOKEN на сервере (или в Настройках панели).",
            "action": "none", "args": {},
        }
    url = (
        f"https://api.cloudflare.com/client/v4/accounts/{cfg['account_id']}"
        f"/ai/run/{cfg['model']}"
    )
    system = cfg["system_prompt"] + ("\n\n" + extra_system if extra_system else "")
    messages = [{"role": "system", "content": system}]
    for h in (history or [])[-8:]:
        if isinstance(h, dict) and h.get("role") in ("user", "assistant") and h.get("content"):
            messages.append({"role": h["role"], "content": str(h["content"])[:1500]})
    messages.append({"role": "user", "content": str(user_message)[:4000]})

    try:
        async with httpx.AsyncClient(timeout=45.0) as client:
            r = await client.post(
                url,
                headers={"Authorization": f"Bearer {cfg['api_token']}", "Content-Type": "application/json"},
                json={"messages": messages, "max_tokens": 900, "temperature": 0.2},
            )
            if r.status_code != 200:
                return {"reply": f"❌ Cloudflare AI: HTTP {r.status_code} {r.text[:200]}", "action": "none", "args": {}}
            data = r.json()
            result = data.get("result", {})
            raw = result.get("response") or result.get("text") or ""
            if isinstance(raw, list):
                raw = "".join(str(x) for x in raw)
            return extract_json(str(raw))
    except Exception as e:
        return {"reply": f"❌ Ошибка Cloudflare AI: {str(e)[:200]}", "action": "none", "args": {}}
