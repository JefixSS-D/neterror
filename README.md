# net_error_bot

FastAPI + Telethon панель управления Telegram-ботом с ИИ-обработкой сообщений (Groq / OpenAI-совместимый API).

## Структура

- `app.py` — веб-панель и запуск (`uvicorn app:app`)
- `config.py` — настройки по умолчанию, пути к БД и каталогам
- `database.py` — работа с SQLite (`data.db`)
- `parser.py`, `incoming.py`, `sender.py`, `spam_check.py`, `warmup.py`, `login.py` — логика аккаунтов, поиска, рассылки и прогрева
- `ai_chat_finder.py`, `file_agent.py` — ИИ-модули
- `templates/`, `static/` — интерфейс панели

`data.db`, `sessions/`, `media/` создаются локально при работе и не хранятся в репозитории (см. `.gitignore`).

## Запуск

```bash
pip install -r requirements.txt
uvicorn app:app --host 0.0.0.0 --port 8000
```

Настройки (Telegram `api_id` / `api_hash`, `groq_api_key`, чаты и ключевые слова) задаются в веб-панели на `/settings`.
