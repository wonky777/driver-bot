"""Запуск: python -m bot"""
import asyncio
import logging
import os

from aiogram import Bot, Dispatcher
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import BotCommand, BotCommandScopeAllGroupChats, BotCommandScopeAllPrivateChats

from .config import load_config
from .db import DB
from .handlers import admin, groups, routing, status


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = load_config()
    os.makedirs(os.path.dirname(cfg.db_path) or ".", exist_ok=True)
    db = DB(cfg.db_path)
    await db.connect(cfg.request_id_start)

    bot = Bot(cfg.token)  # без parse_mode по умолчанию: заявки уходят как обычный текст
    dp = Dispatcher(storage=MemoryStorage(), db=db, cfg=cfg)
    # порядок важен: статусы и служебные команды групп — раньше общей маршрутизации
    dp.include_routers(status.router, groups.router, admin.router, routing.router)

    await bot.set_my_commands([BotCommand(command="admin", description="Панель управления")],
                              scope=BotCommandScopeAllPrivateChats())
    await bot.set_my_commands([], scope=BotCommandScopeAllGroupChats())  # не светим команды в группах
    try:
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    finally:
        await db.close()


if __name__ == "__main__":
    asyncio.run(main())
