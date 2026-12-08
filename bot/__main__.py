"""Запуск: python -m bot"""
import asyncio
import logging
import os

from aiogram import Bot, Dispatcher
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import BotCommand, BotCommandScopeAllGroupChats, BotCommandScopeAllPrivateChats

from .backup import backup_loop
from .config import load_config
from .db import DB
from aiohttp import web

from .handlers import admin, groups, routing, status
from .webapp import make_app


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

    await bot.set_my_commands([BotCommand(command="start", description="Узнать свой Telegram ID")],
                              scope=BotCommandScopeAllPrivateChats())
    for uid in set(cfg.owner_ids) | {a["user_id"] for a in await db.list_admins()}:
        await admin.set_admin_commands(bot, uid)  # полный список команд видят только админы
    await bot.set_my_commands([BotCommand(command="template", description="Шаблон заявки")],
                              scope=BotCommandScopeAllGroupChats())
    backup_task = asyncio.create_task(backup_loop(bot, db, cfg))
    runner = web.AppRunner(make_app(bot, db, cfg))  # мини-приложение «Новая заявка»
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", cfg.port).start()
    try:
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    finally:
        backup_task.cancel()
        await runner.cleanup()
        await db.close()


if __name__ == "__main__":
    asyncio.run(main())
