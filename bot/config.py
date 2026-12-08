import os
from dataclasses import dataclass
from zoneinfo import ZoneInfo

from dotenv import load_dotenv


@dataclass(frozen=True)
class Config:
    token: str
    owner_ids: frozenset[int]
    db_path: str
    request_id_start: int
    album_wait: float
    tz: ZoneInfo
    webapp_url: str = ""      # https://… адрес, где бот отдаёт мини-приложение
    miniapp_direct: bool = False  # в BotFather настроено Main Mini App: кнопка открывает форму сразу
    port: int = 8080


def load_config() -> Config:
    load_dotenv()
    token = os.getenv("BOT_TOKEN", "").strip()
    if not token:
        raise SystemExit("BOT_TOKEN не задан (см. .env.example)")
    owners = frozenset(
        int(x) for x in os.getenv("OWNER_IDS", "").replace(" ", "").split(",") if x
    )
    if not owners:  # бот всё равно стартует: /start в личке покажет ID, его и впишите
        import logging
        logging.warning("OWNER_IDS не задан, админов нет. Напишите боту /start, чтобы узнать свой ID")
    return Config(
        token=token,
        owner_ids=owners,
        db_path=os.getenv("DB_PATH", "data/bot.db"),
        request_id_start=int(os.getenv("REQUEST_ID_START", "1")),
        album_wait=float(os.getenv("ALBUM_WAIT", "1.2")),
        tz=ZoneInfo(os.getenv("TZ_NAME", "Europe/Moscow")),
        webapp_url=os.getenv("WEBAPP_URL", "").rstrip("/"),
        miniapp_direct=os.getenv("MINIAPP_DIRECT", "0") == "1",
        port=int(os.getenv("PORT", "8080")),
    )
