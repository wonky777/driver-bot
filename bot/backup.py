"""Ежедневный бэкап базы: копия на диске (храним 14 последних) + файл владельцам в Telegram."""
import asyncio
import logging
import os
from datetime import datetime, timedelta

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from aiogram.types import FSInputFile

from .config import Config
from .db import DB

log = logging.getLogger(__name__)
KEEP = 14


async def make_backup(db: DB, cfg: Config) -> str:
    folder = os.path.join(os.path.dirname(cfg.db_path) or ".", "backups")
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, f"bot-{datetime.now(cfg.tz):%Y-%m-%d_%H-%M}.db")
    await db.backup_to(path)
    for old in sorted(f for f in os.listdir(folder) if f.endswith(".db"))[:-KEEP]:
        os.remove(os.path.join(folder, old))
    return path


async def send_backup(bot: Bot, db: DB, cfg: Config, to: list[int] | None = None) -> str:
    path = await make_backup(db, cfg)
    total = await db.count_requests()
    for uid in to or sorted(cfg.owner_ids):
        try:
            await bot.send_document(uid, FSInputFile(path), disable_notification=True,
                                    caption=f"💾 Бэкап базы, заявок: {total}. Хранить в надёжном месте — внутри персональные данные.")
        except TelegramAPIError as e:
            log.warning("Бэкап не доставлен %s: %s", uid, e)
    return path


async def backup_loop(bot: Bot, db: DB, cfg: Config, hour: int = 3) -> None:
    while True:
        now = datetime.now(cfg.tz)
        nxt = now.replace(hour=hour, minute=0, second=0, microsecond=0)
        if nxt <= now:
            nxt += timedelta(days=1)
        await asyncio.sleep((nxt - now).total_seconds())
        try:
            await send_backup(bot, db, cfg)
        except Exception:
            log.exception("Ошибка бэкапа")
