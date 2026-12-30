"""Unified server: protected web panel + API + Telegram bot + Cloudflare AI."""
import uvicorn

from core.api import app  # noqa: F401  (registers auth, API and startup hooks)

if __name__ == "__main__":
    uvicorn.run("server:app", host="0.0.0.0", port=8000, reload=False)
