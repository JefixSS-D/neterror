import os

DEFAULT_SETTINGS = {
    "api_id": "1234567",
    "api_hash": "your_api_hash",
    "handler_username": "@your_handler",
    "delay_min": "30",
    "delay_max": "90",
    "groq_api_key": "",
    "groq_proxy_url": "",
    "target_chats": "\n".join([
        "newBarahol",
        "baraholka_minsk_belarus",
        "vape_baraholka_by",
        "vape_baraholka_minsk",
        "palatkinby",
        "lunxp",
        "auction_bambino",
        "baby_resell",
        "baraholka_dzerzhinsk",
        "baraholka_kobrin",
        "kuplyu_prodam_grodno",
    ]),
    "search_keywords": "\n".join([
        "барахолка беларусь",
        "барахолка минск",
        "вейп барахолка",
        "продам минск",
        "куплю продам рб",
        "реселл беларусь",
        "кроссовки минск",
        "одежда барахолка",
    ]),
}

DB_PATH = os.environ.get("NE_DB_PATH", "data.db")
SESSIONS_DIR = os.environ.get("NE_SESSIONS_DIR", "sessions")
MEDIA_DIR = os.environ.get("NE_MEDIA_DIR", "media")