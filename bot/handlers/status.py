"""Кнопки статусов под заявкой в чате партнёра. «Перенос даты» спрашивает новую дату."""
import logging
import re

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.types import CallbackQuery, ForceReply, Message, ReplyParameters

from ..common import STATUSES, StatusCb, status_kb
from ..db import DB

log = logging.getLogger(__name__)
router = Router(name="status")
ASK_RE = re.compile(r"^📅 Заявка №(\d+)")


async def notify_managers(bot: Bot, db: DB, req, text: str) -> None:
    if await db.get_setting("notify_managers") != "1":
        return
    name = req["client_name"] or "без имени"
    try:
        await bot.send_message(
            req["source_chat_id"], f"Заявка №{req['id']}. {name}. {text}",
            reply_parameters=ReplyParameters(message_id=req["source_message_id"], allow_sending_without_reply=True),
        )
    except TelegramAPIError as e:
        log.warning("Не удалось уведомить менеджеров по заявке %s: %s", req["id"], e)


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
    if req["status"] == code and code != "resched":
        await cb.answer(f"Статус уже: {STATUSES[code]}")
        return

    if req["status"] != code:
        await db.set_status(req["id"], code, cb.from_user.id)
    try:
        await cb.message.edit_reply_markup(reply_markup=status_kb(req["id"], code))
    except TelegramBadRequest:
        pass

    if code == "resched":  # дату спрашиваем, менеджерам сообщим уже с ней
        await cb.answer()
        await bot.send_message(
            cb.message.chat.id,
            f"📅 Заявка №{req['id']}: на какую дату перенос?\n"
            f"💡 Ответьте на это сообщение, например: 18 декабря или 18.12 в 10:00",
            reply_markup=ForceReply(selective=False, input_field_placeholder="Новая дата"),
            reply_parameters=ReplyParameters(message_id=cb.message.message_id, allow_sending_without_reply=True),
        )
        return
    await cb.answer(f"Статус: {STATUSES[code]}")
    await notify_managers(bot, db, req, f"Статус: {STATUSES[code].lower()}")


@router.message(F.reply_to_message.text.regexp(ASK_RE), F.text)
async def on_resched_date(m: Message, bot: Bot, db: DB) -> None:
    if m.reply_to_message.from_user.id != bot.id:
        return
    req = await db.get_request(int(ASK_RE.match(m.reply_to_message.text).group(1)))
    if not req or m.chat.id != req["partner_chat_id"]:
        return
    value = m.text.strip()[:100]
    await db.set_resched_date(req["id"], value, m.from_user.id)
    await m.reply(f"✅ Заявка №{req['id']}: перенос на {value} сохранён.")
    await notify_managers(bot, db, req, f"Перенос на {value}")
