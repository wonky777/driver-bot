"""Подключение групп: бот добавлен в чат, команды /source /partner /tag /unregister."""
from aiogram import Bot, F, Router
from aiogram.filters import ChatMemberUpdatedFilter, Command, CommandObject, JOIN_TRANSITION
from aiogram.types import CallbackQuery, ChatMemberUpdated, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from ..common import IsAdmin, RegisterCb, h, user_is_admin
from ..config import Config
from ..db import DB
from ..parsing import norm_tag, valid_tag_name

router = Router(name="groups")
GROUPS = F.chat.type.in_({"group", "supergroup"})

KIND_TEXT = {
    "source": "📥 Рабочий чат менеджеров: сообщения с хештегами будут уходить партнёрам.",
    "partner": "🤝 Чат партнёра: сюда будут приходить заявки. Привяжите хештег: /tag ИМЯ",
}


def register_kb():
    b = InlineKeyboardBuilder()
    b.button(text="📥 Рабочий чат менеджеров", callback_data=RegisterCb(kind="source"))
    b.button(text="🤝 Чат партнёра", callback_data=RegisterCb(kind="partner"))
    b.button(text="Не подключать", callback_data=RegisterCb(kind="no"))
    b.adjust(1)
    return b.as_markup()


@router.my_chat_member(ChatMemberUpdatedFilter(JOIN_TRANSITION), GROUPS)
async def bot_added(ev: ChatMemberUpdated, bot: Bot, db: DB, cfg: Config) -> None:
    if await user_is_admin(ev.from_user.id, db, cfg):
        await bot.send_message(ev.chat.id, "Бот добавлен. Что это за чат?", reply_markup=register_kb())
    else:
        await bot.send_message(
            ev.chat.id, "Бот добавлен. Подключить чат может только администратор бота командой /source или /partner."
        )


@router.callback_query(RegisterCb.filter(), IsAdmin())
async def register_cb(cb: CallbackQuery, callback_data: RegisterCb, db: DB) -> None:
    chat = cb.message.chat
    if callback_data.kind == "no":
        await cb.message.edit_text("Чат не подключён. Подключить позже: /source или /partner")
        return
    await db.upsert_chat(chat.id, chat.title or str(chat.id), callback_data.kind)
    await cb.message.edit_text(f"Готово. {KIND_TEXT[callback_data.kind]}")


@router.callback_query(RegisterCb.filter())
async def register_cb_denied(cb: CallbackQuery) -> None:
    await cb.answer("Только для администраторов бота", show_alert=True)


@router.message(Command("source", "partner"), GROUPS, IsAdmin())
async def register_cmd(m: Message, command: CommandObject, db: DB) -> None:
    kind = command.command
    await db.upsert_chat(m.chat.id, m.chat.title or str(m.chat.id), kind)
    await m.reply(f"Готово. {KIND_TEXT[kind]}")


@router.message(Command("tag"), GROUPS, IsAdmin())
async def tag_cmd(m: Message, command: CommandObject, db: DB) -> None:
    chat = await db.get_chat(m.chat.id)
    if not chat or chat["kind"] != "partner":
        await m.reply("Сначала подключите этот чат как чат партнёра: /partner")
        return
    names = [valid_tag_name(x) for x in (command.args or "").replace(",", " ").split()]
    if not names or None in names:
        await m.reply("Формат: /tag GRIFON (можно несколько через пробел). Буквы, цифры, _")
        return
    for name in names:
        await db.bind_tag_by_name(norm_tag(name), name.upper(), m.chat.id)
    await m.reply("Привязано к этому чату: " + ", ".join(f"#{n.upper()}" for n in names))


@router.message(Command("unregister"), GROUPS, IsAdmin())
async def unregister_cmd(m: Message, db: DB) -> None:
    await db.delete_chat(m.chat.id)
    await m.reply("Чат отключён от бота. Привязанные к нему хештеги остались без чата.")


@router.message(Command("chatinfo"), GROUPS, IsAdmin())
async def chatinfo_cmd(m: Message, db: DB) -> None:
    chat = await db.get_chat(m.chat.id)
    if not chat:
        await m.reply(f"Чат не подключён. ID: <code>{m.chat.id}</code>", parse_mode="HTML")
        return
    tags = await db.tags_for_chat(m.chat.id)
    kind = "рабочий" if chat["kind"] == "source" else "партнёр"
    state = "активен" if chat["active"] else "отключён"
    tag_line = ", ".join(f"#{h(t['display'])}" for t in tags) or "—"
    await m.reply(
        f"Тип: {kind}, {state}\nID: <code>{m.chat.id}</code>\nХештеги: {tag_line}", parse_mode="HTML"
    )


@router.message(F.migrate_to_chat_id)
async def migrated(m: Message, db: DB) -> None:
    await db.migrate_chat(m.chat.id, m.migrate_to_chat_id)


@router.message(F.new_chat_title)
async def renamed(m: Message, db: DB) -> None:
    if await db.get_chat(m.chat.id):
        await db.set_chat_title(m.chat.id, m.new_chat_title)
