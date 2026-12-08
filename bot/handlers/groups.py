"""Подключение групп. Всё служебное — в личке админа, в самих чатах бот молчит."""
import asyncio
import logging

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import (
    ChatMemberUpdatedFilter, Command, CommandObject, CommandStart, JOIN_TRANSITION, LEAVE_TRANSITION,
)
from aiogram.types import CallbackQuery, ChatMemberUpdated, InlineKeyboardButton, Message, WebAppInfo
from aiogram.utils.keyboard import InlineKeyboardBuilder

from ..common import ChatCb, IsAdmin, RegisterCb, h, post_form_button, register_kb, user_is_admin
from ..config import Config
from ..db import DB
from ..parsing import FORM_TEMPLATE, norm_tag, valid_tag_name

log = logging.getLogger(__name__)
router = Router(name="groups")
GROUPS = F.chat.type.in_({"group", "supergroup"})


async def dm_or_group(bot: Bot, user_id: int, chat_id: int, text: str, **kw) -> None:
    """Пишет админу в личку; если нельзя (он не нажимал /start) — в группу, с автоудалением."""
    try:
        await bot.send_message(user_id, text, parse_mode="HTML", **kw)
    except TelegramAPIError:
        msg = await bot.send_message(chat_id, text + "\n\n<i>Откройте бота в личке, чтобы такие сообщения не попадали в чат.</i>",
                                     parse_mode="HTML", **kw)
        if "reply_markup" not in kw:
            asyncio.create_task(_delete_later(bot, chat_id, msg.message_id, 20))


async def _delete_later(bot: Bot, chat_id: int, message_id: int, delay: int) -> None:
    await asyncio.sleep(delay)
    try:
        await bot.delete_message(chat_id, message_id)
    except TelegramAPIError:
        pass


async def _hide_command(m: Message) -> None:
    try:  # получится, если у бота есть право удалять сообщения
        await m.delete()
    except TelegramAPIError:
        pass


@router.message(CommandStart(deep_link=True), F.chat.type == "private", F.text.regexp(r"^/start form_(-?\d+)$"))
async def open_form(m: Message, cfg: Config, db: DB) -> None:
    src = int(m.text.split("form_", 1)[1])
    chat = await db.get_chat(src)
    if not cfg.webapp_url or not chat or chat["kind"] != "source":
        await m.answer("Форма сейчас недоступна. Напишите администратору.")
        return
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="📝 Открыть форму", web_app=WebAppInfo(url=f"{cfg.webapp_url}/app?src={src}")))
    await m.answer(f"Новая заявка из чата «{chat['title']}». Нажмите кнопку, откроется форма.", reply_markup=b.as_markup())


@router.message(Command("form"), GROUPS, IsAdmin())
async def form_cmd(m: Message, bot: Bot, db: DB, cfg: Config) -> None:
    await _hide_command(m)
    chat = await db.get_chat(m.chat.id)
    if not chat or chat["kind"] != "source":
        await dm_or_group(bot, m.from_user.id, m.chat.id, "Кнопка формы ставится только в рабочем чате менеджеров.")
        return
    _, text = await post_form_button(bot, cfg, m.chat.id)
    await dm_or_group(bot, m.from_user.id, m.chat.id, text)


@router.message(Command("template", "shablon"))
async def template_cmd(m: Message) -> None:
    await m.reply("Шаблон заявки. Скопируйте, заполните и поставьте хештег партнёра:\n\n"
                  f"{FORM_TEMPLATE}\n\n#ТЕГ\n\n"
                  "💡 Ошиблись или забыли поле? Не пишите заново: нажмите на своё сообщение, выберите «Изменить» и допишите. "
                  "Бот отправит заявку сам.\n"
                  "💡 Хотите, чтобы партнёр мог связаться с вами? Напишите свой контакт в «Комментарий». "
                  "Всё, что написано вне полей формы, партнёр не увидит.")


@router.my_chat_member(ChatMemberUpdatedFilter(JOIN_TRANSITION), GROUPS)
async def bot_added(ev: ChatMemberUpdated, bot: Bot, db: DB, cfg: Config) -> None:
    title = ev.chat.title or str(ev.chat.id)
    if await db.get_chat(ev.chat.id):
        return
    await db.add_pending(ev.chat.id, title, ev.from_user.id)
    if await user_is_admin(ev.from_user.id, db, cfg):
        await dm_or_group(bot, ev.from_user.id, ev.chat.id,
                          f"Меня добавили в <b>{h(title)}</b>. Что это за чат?\n\n"
                          "📥 <b>Рабочий чат менеджеров</b>: отсюда заявки с хештегами будут уходить партнёрам.\n"
                          "🤝 <b>Чат партнёра</b>: сюда будут приходить заявки. Следующим шагом выберете его хештег.\n\n"
                          "В самом чате я ничего писать не буду.", reply_markup=register_kb(ev.chat.id))
    else:  # добавил не админ — сообщаем владельцам, в группе молчим
        for owner in cfg.owner_ids:
            try:
                await bot.send_message(owner, f"Меня добавили в <b>{h(title)}</b> (добавил ID {ev.from_user.id}). "
                                              f"Что это за чат?", parse_mode="HTML", reply_markup=register_kb(ev.chat.id))
            except TelegramAPIError:
                pass


@router.my_chat_member(ChatMemberUpdatedFilter(LEAVE_TRANSITION), GROUPS)
async def bot_removed(ev: ChatMemberUpdated, bot: Bot, db: DB, cfg: Config) -> None:
    await db.remove_pending(ev.chat.id)
    chat = await db.get_chat(ev.chat.id)
    if chat:
        await db.set_chat_active(ev.chat.id, False)
        for owner in cfg.owner_ids:
            try:
                await bot.send_message(owner, f"⚠️ Меня удалили из чата <b>{h(chat['title'])}</b>. "
                                              f"Чат отключён, заявки туда не уходят.", parse_mode="HTML")
            except TelegramAPIError:
                pass


@router.callback_query(RegisterCb.filter(), IsAdmin())
async def register_cb(cb: CallbackQuery, callback_data: RegisterCb, bot: Bot, db: DB) -> None:
    from .admin import partner_tag_picker  # выбор хештега живёт в админке

    cid = callback_data.chat_id
    pending = await db.get_pending(cid)
    known = await db.get_chat(cid)
    title = (pending and pending["title"]) or (known and known["title"]) or str(cid)
    in_group = cb.message.chat.type != "private"
    if callback_data.kind == "no":
        await db.remove_pending(cid)
        if in_group:
            await cb.message.delete()
        else:
            await cb.message.edit_text(f"«{h(title)}» не подключён.", parse_mode="HTML")
        return
    await db.upsert_chat(cid, title, callback_data.kind)
    if in_group:  # убираем следы из чата, продолжаем в личке
        await cb.message.delete()
        await cb.answer("Готово. Остальное в личке с ботом")
        if callback_data.kind == "partner":
            await dm_or_group(bot, cb.from_user.id, cid, f"<b>{h(title)}</b> подключён как чат партнёра. Привяжите хештег: /chats")
        return
    if callback_data.kind == "source":
        b = InlineKeyboardBuilder()
        b.button(text="📌 Поставить в чат кнопку «Новая заявка»", callback_data=ChatCb(action="pinform", chat_id=cid))
        await cb.message.edit_text(f"✅ <b>{h(title)}</b> подключён как рабочий чат менеджеров.\n\n"
                                   f"💡 Поставьте в чат кнопку с формой заявки: менеджеры будут открывать её одним нажатием.",
                                   parse_mode="HTML", reply_markup=b.as_markup())
    else:
        await partner_tag_picker(cb, db, cid, first_time=True)


@router.callback_query(RegisterCb.filter())
async def register_cb_denied(cb: CallbackQuery) -> None:
    await cb.answer("Только для администраторов бота", show_alert=True)


# ---- команды в группе (запасной путь): команду удаляем, ответ — в личку ----
@router.message(Command("source", "partner"), GROUPS, IsAdmin())
async def register_cmd(m: Message, command: CommandObject, bot: Bot, db: DB) -> None:
    await _hide_command(m)
    await db.upsert_chat(m.chat.id, m.chat.title or str(m.chat.id), command.command)
    kind = "рабочий чат менеджеров" if command.command == "source" else "чат партнёра"
    await dm_or_group(bot, m.from_user.id, m.chat.id, f"✅ <b>{h(m.chat.title)}</b> подключён: {kind}.")


@router.message(Command("tag"), GROUPS, IsAdmin())
async def tag_cmd(m: Message, command: CommandObject, bot: Bot, db: DB) -> None:
    await _hide_command(m)
    chat = await db.get_chat(m.chat.id)
    if not chat or chat["kind"] != "partner":
        await dm_or_group(bot, m.from_user.id, m.chat.id, f"<b>{h(m.chat.title)}</b> ещё не подключён как чат партнёра.")
        return
    names = [valid_tag_name(x) for x in (command.args or "").replace(",", " ").split()]
    if not names or None in names:
        await dm_or_group(bot, m.from_user.id, m.chat.id, "Формат: /tag GRIFON (буквы, цифры, _)")
        return
    for name in names:
        await db.bind_tag_by_name(norm_tag(name), name.upper(), m.chat.id)
    await dm_or_group(bot, m.from_user.id, m.chat.id,
                      f"<b>{h(m.chat.title)}</b>: привязано " + ", ".join(f"#{n.upper()}" for n in names))


@router.message(Command("unregister"), GROUPS, IsAdmin())
async def unregister_cmd(m: Message, bot: Bot, db: DB) -> None:
    await _hide_command(m)
    await db.delete_chat(m.chat.id)
    await dm_or_group(bot, m.from_user.id, m.chat.id, f"<b>{h(m.chat.title)}</b> отключён от бота.")


@router.message(F.migrate_to_chat_id)
async def migrated(m: Message, db: DB) -> None:
    await db.migrate_chat(m.chat.id, m.migrate_to_chat_id)


@router.message(F.new_chat_title)
async def renamed(m: Message, db: DB) -> None:
    if await db.get_chat(m.chat.id):
        await db.set_chat_title(m.chat.id, m.new_chat_title)
