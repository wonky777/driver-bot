"""Кнопки статусов под заявкой в чате партнёра."""
import logging

from aiogram import Bot, Router
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.types import CallbackQuery, ReplyParameters

from ..common import STATUSES, StatusCb, status_kb
from ..db import DB

log = logging.getLogger(__name__)
router = Router(name="status")


@router.callback_query(StatusCb.filter())
async def on_status(cb: CallbackQuery, callback_data: StatusCb, bot: Bot, db: DB) -> None:
    req = await db.get_request(callback_data.req)
    if not req or cb.message is None or cb.message.chat.id != req["partner_chat_id"]:
        await cb.answer("Заявка не найдена", show_alert=True)
        return
    code = callback_data.code
    if code not in STATUSES:
        await cb.answer()
        return
    if req["status"] == code:
        await cb.answer(f"Статус уже: {STATUSES[code]}")
        return

    await db.set_status(req["id"], code, cb.from_user.id)
    try:
        await cb.message.edit_reply_markup(reply_markup=status_kb(req["id"], code))
    except TelegramBadRequest:
        pass
    await cb.answer(f"Статус: {STATUSES[code]}")

    if await db.get_setting("notify_managers") == "1":
        name = req["client_name"] or "без имени"
        try:
            await bot.send_message(
                req["source_chat_id"],
                f"Заявка №{req['id']}. {name}. Статус: {STATUSES[code].lower()}",
                reply_parameters=ReplyParameters(
                    message_id=req["source_message_id"], allow_sending_without_reply=True
                ),
            )
        except TelegramAPIError as e:
            log.warning("Не удалось уведомить менеджеров по заявке %s: %s", req["id"], e)
