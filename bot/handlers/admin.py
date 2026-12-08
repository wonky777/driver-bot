"""Админ-панель в личке с ботом: /admin."""
import csv
import io
from datetime import datetime, timedelta

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandObject, CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import BotCommand, BotCommandScopeChat, BufferedInputFile, CallbackQuery, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from ..common import (
    ADMIN_COMMANDS, STATUS_LABELS, AdminCb, ChatCb, ChatTag, register_kb, HistPage, IsAdmin, Menu, ReqCb, RouteCb, SettingCb, TagBind, TagCb,
    back_btn, fmt_ts, h,
)
from ..config import Config
from ..db import DB
from ..backup import send_backup
from ..parsing import FIELD_TITLES, FORM_FIELDS, FORM_TEMPLATE, norm_tag, valid_tag_name

router = Router(name="admin")
router.message.filter(F.chat.type == "private")

PAGE = 10


class AddTag(StatesGroup):
    name = State()


class RenameTag(StatesGroup):
    name = State()


class AddAdmin(StatesGroup):
    user = State()


class FindReq(StatesGroup):
    number = State()


async def show(target: Message | CallbackQuery, text: str, b: InlineKeyboardBuilder | None = None) -> None:
    markup = b.as_markup() if b else None
    if isinstance(target, CallbackQuery):
        try:
            await target.message.edit_text(text, reply_markup=markup, parse_mode="HTML")
        except TelegramBadRequest as e:
            if "not modified" not in str(e):
                await target.message.answer(text, reply_markup=markup, parse_mode="HTML")
        await target.answer()
    else:
        await target.answer(text, reply_markup=markup, parse_mode="HTML")


# ---------------- вход ----------------
@router.message(CommandStart(), ~IsAdmin())
async def start_guest(m: Message) -> None:
    await m.answer(f"Это служебный бот для передачи заявок.\n\nВаш Telegram ID: <code>{m.from_user.id}</code>\n"
                   f"Чтобы стать администратором, отправьте этот номер владельцу бота.",
                   parse_mode="HTML")


@router.message(Command("start", "admin", "cancel"), IsAdmin())
async def main_menu_cmd(m: Message, state: FSMContext, db: DB) -> None:
    await state.clear()
    await set_admin_commands(m.bot, m.from_user.id)
    await main_menu(m, db)


@router.callback_query(Menu.filter(F.section == "main"), IsAdmin())
async def main_menu_cb(cb: CallbackQuery, state: FSMContext, db: DB) -> None:
    await state.clear()
    await main_menu(cb, db)


async def main_menu(target, db: DB | None = None) -> None:
    b = InlineKeyboardBuilder()
    pending = await db.list_pending() if db else []
    if pending:
        b.button(text=f"🆕 Новые чаты, ждут подключения: {len(pending)}", callback_data=Menu(section="new"))
    for text, sec in [
        ("📥 Рабочие чаты", "src"), ("🤝 Партнёры", "prt"), ("#️⃣ Хештеги", "tags"),
        ("📋 История заявок", "hist"), ("📊 Статистика", "stats"), ("👮 Администраторы", "admins"),
        ("⚙️ Настройки", "settings"), ("📤 Выгрузка CSV", "export"), ("💾 Бэкап сейчас", "backup"),
    ]:
        b.button(text=text, callback_data=Menu(section=sec))
    b.adjust(*([1] if pending else []), 2)
    await show(target, "<b>Панель управления</b>\n\n💡 Быстрые команды есть в меню слева от поля ввода. Справка: /help", b)


# ---------------- чаты ----------------
@router.callback_query(Menu.filter(F.section.in_({"src", "prt"})), IsAdmin())
async def chats_list(cb: CallbackQuery, callback_data: Menu, db: DB) -> None:
    kind = "source" if callback_data.section == "src" else "partner"
    chats = await db.list_chats(kind)
    title = "Рабочие чаты менеджеров" if kind == "source" else "Чаты партнёров"
    text = (f"<b>{title}</b>\n\n🟢 активен · ⏸ отключён\n\n"
            "💡 Чтобы добавить чат, добавьте бота в группу. Вопрос «что это за чат?» придёт сюда, в личку. "
            "В самой группе бот ничего не пишет.")
    if not chats:
        text += "\n\nПока пусто."
    b = InlineKeyboardBuilder()
    for c in chats:
        b.button(text=f"{'🟢' if c['active'] else '⏸'} {c['title']}", callback_data=ChatCb(action="open", chat_id=c["chat_id"]))
    back_btn(b)
    b.adjust(1)
    await show(cb, text, b)


async def chat_card(cb: CallbackQuery, db: DB, chat_id: int) -> None:
    c = await db.get_chat(chat_id)
    if not c:
        await cb.answer("Чат не найден", show_alert=True)
        return
    b = InlineKeyboardBuilder()
    lines = [f"<b>{h(c['title'])}</b>", f"ID: <code>{c['chat_id']}</code>",
             f"Статус: {'🟢 активен' if c['active'] else '⏸ отключён'}"]
    if c["kind"] == "source":
        allowed = await db.allowed_tag_ids(chat_id)
        tags = {t["id"]: t["display"] for t in await db.list_tags()}
        routes = ", ".join(f"#{h(tags[i])}" for i in allowed if i in tags) if allowed else "все хештеги"
        lines.append(f"Разрешённые направления: {routes}")
        b.button(text="🔀 Направления", callback_data=ChatCb(action="routes", chat_id=chat_id))
        b.button(text="📌 Кнопка «Новая заявка» в чат", callback_data=ChatCb(action="pinform", chat_id=chat_id))
        section = "src"
    else:
        tags = await db.tags_for_chat(chat_id)
        lines.append("Хештеги: " + (", ".join(f"#{h(t['display'])}" for t in tags) or "не привязаны"))
        b.button(text="#️⃣ Хештеги этого чата", callback_data=ChatCb(action="tags", chat_id=chat_id))
        section = "prt"
    b.button(text="⏸ Отключить" if c["active"] else "▶️ Включить", callback_data=ChatCb(action="toggle", chat_id=chat_id))
    b.button(text="🗑 Удалить", callback_data=ChatCb(action="del", chat_id=chat_id))
    back_btn(b, section)
    b.adjust(1)
    await show(cb, "\n".join(lines), b)


@router.callback_query(ChatCb.filter(F.action == "newtag"), IsAdmin())
async def chat_new_tag(cb: CallbackQuery, callback_data: ChatCb, state: FSMContext) -> None:
    await state.set_state(AddTag.name)
    await state.update_data(bind_chat=callback_data.chat_id)
    b = InlineKeyboardBuilder()
    b.button(text="Отмена", callback_data=ChatCb(action="tags", chat_id=callback_data.chat_id))
    await show(cb, "Пришлите название хештега, например <code>GRIFON</code>", b)


@router.callback_query(ChatCb.filter(F.action == "pinform"), IsAdmin())
async def chat_pin_form(cb: CallbackQuery, callback_data: ChatCb, cfg: Config) -> None:
    _, text = await post_form_button(cb.bot, cfg, callback_data.chat_id)
    await cb.answer(text, show_alert=True)


@router.callback_query(ChatCb.filter(), IsAdmin())
async def chat_action(cb: CallbackQuery, callback_data: ChatCb, db: DB, state: FSMContext) -> None:
    await state.clear()
    cid, act = callback_data.chat_id, callback_data.action
    c = await db.get_chat(cid)
    if not c:
        await cb.answer("Чат не найден", show_alert=True)
        return
    if act == "toggle":
        await db.set_chat_active(cid, not c["active"])
    elif act == "del":
        b = InlineKeyboardBuilder()
        b.button(text="Да, удалить", callback_data=ChatCb(action="del_ok", chat_id=cid))
        b.button(text="Отмена", callback_data=ChatCb(action="open", chat_id=cid))
        b.adjust(1)
        await show(cb, f"Удалить чат <b>{h(c['title'])}</b> из бота? История заявок сохранится.", b)
        return
    elif act == "del_ok":
        await db.delete_chat(cid)
        await chats_list(cb, Menu(section="src" if c["kind"] == "source" else "prt"), db)
        return
    elif act == "routes":
        await routes_screen(cb, db, cid)
        return
    elif act == "tags":
        await partner_tag_picker(cb, db, cid)
        return
    await chat_card(cb, db, cid)


async def partner_tag_picker(target, db: DB, chat_id: int, first_time: bool = False) -> None:
    c = await db.get_chat(chat_id)
    tags = await db.list_tags()
    b = InlineKeyboardBuilder()
    for t in tags:
        mark = "✅" if t["chat_id"] == chat_id else ("↪️" if t["chat_id"] else "▫️")
        b.button(text=f"{mark} #{t['display']}", callback_data=ChatTag(chat_id=chat_id, tag_id=t["id"]))
    b.button(text="➕ Новый хештег", callback_data=ChatCb(action="newtag", chat_id=chat_id))
    b.button(text="Готово", callback_data=ChatCb(action="open", chat_id=chat_id))
    b.adjust(*([2] * ((len(tags) + 1) // 2)), 1, 1)
    head = f"✅ <b>{h(c['title'])}</b> подключён как чат партнёра.\n\n" if first_time else f"<b>{h(c['title'])}</b>\n\n"
    await show(target, head + "Какие хештеги отправлять в этот чат? Нажмите, чтобы привязать или отвязать.\n"
                              "✅ этот чат · ↪️ сейчас привязан к другому партнёру · ▫️ свободен", b)


@router.callback_query(ChatTag.filter(), IsAdmin())
async def chat_tag_toggle(cb: CallbackQuery, callback_data: ChatTag, db: DB) -> None:
    t = await db.get_tag(callback_data.tag_id)
    if t:
        new = None if t["chat_id"] == callback_data.chat_id else callback_data.chat_id
        await db.update_tag(t["id"], chat_id=new)
    await partner_tag_picker(cb, db, callback_data.chat_id)


@router.callback_query(Menu.filter(F.section == "new"), IsAdmin())
async def pending_list(cb: CallbackQuery, db: DB) -> None:
    pending = await db.list_pending()
    if not pending:
        await show(cb, "Новых чатов нет. Добавьте бота в группу, и вопрос придёт сюда.", _back())
        return
    await cb.answer()
    for p in pending:
        await cb.message.answer(f"<b>{h(p['title'])}</b>: что это за чат?", parse_mode="HTML",
                                reply_markup=register_kb(p["chat_id"]))


def _back(section: str = "main") -> InlineKeyboardBuilder:
    b = InlineKeyboardBuilder()
    back_btn(b, section)
    return b


async def routes_screen(cb: CallbackQuery, db: DB, chat_id: int) -> None:
    allowed = await db.allowed_tag_ids(chat_id)
    b = InlineKeyboardBuilder()
    for t in await db.list_tags():
        b.button(text=f"{'✅' if t['id'] in allowed else '▫️'} #{t['display']}",
                 callback_data=RouteCb(chat_id=chat_id, tag_id=t["id"]))
    b.button(text="‹ Назад", callback_data=ChatCb(action="open", chat_id=chat_id))
    b.adjust(2)
    await show(cb, "<b>Разрешённые направления</b>\n\nОтметьте хештеги, которые можно отправлять из этого чата.\n"
                   "Если ничего не отмечено, разрешены все.", b)


@router.callback_query(RouteCb.filter(), IsAdmin())
async def route_toggle(cb: CallbackQuery, callback_data: RouteCb, db: DB) -> None:
    await db.toggle_route(callback_data.chat_id, callback_data.tag_id)
    await routes_screen(cb, db, callback_data.chat_id)


# ---------------- хештеги ----------------
@router.callback_query(Menu.filter(F.section == "tags"), IsAdmin())
async def tags_list(cb: CallbackQuery, db: DB, state: FSMContext) -> None:
    await state.clear()
    tags = await db.list_tags()
    b = InlineKeyboardBuilder()
    b.button(text="➕ Добавить хештег", callback_data=TagCb(action="new", tag_id=0))
    for t in tags:
        ok = t["active"] and t["chat_id"] and t["chat_active"]
        b.button(text=f"{'🟢' if ok else '⏸'} #{t['display']} → {t['chat_title'] or 'нет чата'}",
                 callback_data=TagCb(action="open", tag_id=t["id"]))
    back_btn(b)
    b.adjust(1)
    await show(cb, "<b>Хештеги</b>\n\nРегистр не важен: #grifon = #GRIFON. Кириллица поддерживается.", b)


async def tag_card(target, db: DB, tag_id: int) -> None:
    t = await db.get_tag(tag_id)
    if not t:
        await show(target, "Хештег не найден")
        return
    b = InlineKeyboardBuilder()
    b.button(text="🔗 Сменить чат", callback_data=TagCb(action="rebind", tag_id=tag_id))
    b.button(text="✏️ Переименовать", callback_data=TagCb(action="rename", tag_id=tag_id))
    b.button(text="⏸ Отключить" if t["active"] else "▶️ Включить", callback_data=TagCb(action="toggle", tag_id=tag_id))
    b.button(text="🗑 Удалить", callback_data=TagCb(action="del", tag_id=tag_id))
    back_btn(b, "tags")
    b.adjust(2, 2, 1)
    await show(target, f"<b>#{h(t['display'])}</b>\nЧат: {h(t['chat_title'] or 'не привязан')}\n"
                       f"Статус: {'🟢 активен' if t['active'] else '⏸ отключён'}", b)


async def pick_chat(target, tag_id: int, db: DB, title: str) -> None:
    chats = await db.list_chats("partner")
    b = InlineKeyboardBuilder()
    for c in chats:
        b.button(text=c["title"], callback_data=TagBind(tag_id=tag_id, chat_id=c["chat_id"]))
    back_btn(b, "tags", "Отмена")
    b.adjust(1)
    hint = "" if chats else "\n\nНет чатов партнёров. Сначала добавьте бота в чат партнёра и выберите «Чат партнёра»."
    await show(target, title + hint, b)


@router.callback_query(TagCb.filter(), IsAdmin())
async def tag_action(cb: CallbackQuery, callback_data: TagCb, db: DB, state: FSMContext) -> None:
    tid, act = callback_data.tag_id, callback_data.action
    if act == "new":
        await state.set_state(AddTag.name)
        b = InlineKeyboardBuilder()
        back_btn(b, "tags", "Отмена")
        await show(cb, "Пришлите название хештега, например <code>GRIFON</code> или <code>#ЛЕВЕЛАП</code>", b)
        return
    t = await db.get_tag(tid)
    if not t:
        await cb.answer("Хештег не найден", show_alert=True)
        return
    if act == "toggle":
        await db.update_tag(tid, active=int(not t["active"]))
    elif act == "rebind":
        await pick_chat(cb, tid, db, f"В какой чат отправлять <b>#{h(t['display'])}</b>?")
        return
    elif act == "rename":
        await state.set_state(RenameTag.name)
        await state.update_data(tag_id=tid)
        b = InlineKeyboardBuilder()
        back_btn(b, "tags", "Отмена")
        await show(cb, f"Новое название для <b>#{h(t['display'])}</b>:", b)
        return
    elif act == "del":
        b = InlineKeyboardBuilder()
        b.button(text="Да, удалить", callback_data=TagCb(action="del_ok", tag_id=tid))
        b.button(text="Отмена", callback_data=TagCb(action="open", tag_id=tid))
        b.adjust(1)
        await show(cb, f"Удалить <b>#{h(t['display'])}</b>?", b)
        return
    elif act == "del_ok":
        await db.delete_tag(tid)
        await tags_list(cb, db, state)
        return
    await tag_card(cb, db, tid)


@router.message(AddTag.name, IsAdmin())
async def add_tag_name(m: Message, db: DB, state: FSMContext) -> None:
    name = valid_tag_name(m.text or "")
    if not name:
        await m.answer("Только буквы, цифры и _ без пробелов, до 40 символов. Ещё раз:")
        return
    if await db.get_tag_by_name(norm_tag(name)):
        await m.answer("Такой хештег уже есть. Другое название:")
        return
    data = await state.get_data()
    if data.get("bind_chat"):
        await db.add_tag(norm_tag(name), name.upper(), data["bind_chat"])
        await state.clear()
        await partner_tag_picker(m, db, data["bind_chat"])
        return
    await state.update_data(new_tag=name)
    await pick_chat(m, 0, db, f"В какой чат отправлять <b>#{h(name.upper())}</b>?")


@router.callback_query(TagBind.filter(), IsAdmin())
async def tag_bind(cb: CallbackQuery, callback_data: TagBind, db: DB, state: FSMContext) -> None:
    if callback_data.tag_id == 0:
        name = (await state.get_data()).get("new_tag")
        if not name:
            await cb.answer("Начните заново", show_alert=True)
            return
        tid = await db.add_tag(norm_tag(name), name.upper(), callback_data.chat_id)
    else:
        tid = callback_data.tag_id
        await db.update_tag(tid, chat_id=callback_data.chat_id)
    await state.clear()
    await tag_card(cb, db, tid)


@router.message(RenameTag.name, IsAdmin())
async def rename_tag(m: Message, db: DB, state: FSMContext) -> None:
    name = valid_tag_name(m.text or "")
    tid = (await state.get_data()).get("tag_id")
    if not name:
        await m.answer("Только буквы, цифры и _ без пробелов. Ещё раз:")
        return
    existing = await db.get_tag_by_name(norm_tag(name))
    if existing and existing["id"] != tid:
        await m.answer("Такой хештег уже есть. Другое название:")
        return
    await db.update_tag(tid, name=norm_tag(name), display=name.upper())
    await state.clear()
    await tag_card(m, db, tid)


# ---------------- история ----------------
@router.callback_query(Menu.filter(F.section == "hist"), IsAdmin())
async def hist_menu(cb: CallbackQuery, db: DB, cfg: Config, state: FSMContext) -> None:
    await state.clear()
    await hist_page(cb, db, cfg, 0)


@router.callback_query(HistPage.filter(), IsAdmin())
async def hist_page_cb(cb: CallbackQuery, callback_data: HistPage, db: DB, cfg: Config) -> None:
    await hist_page(cb, db, cfg, callback_data.offset)


async def hist_page(cb: CallbackQuery, db: DB, cfg: Config, offset: int) -> None:
    total = await db.count_requests()
    rows = await db.recent_requests(PAGE, offset)
    b = InlineKeyboardBuilder()
    b.button(text="🔎 Найти по номеру", callback_data=Menu(section="find"))
    for r in rows:
        b.button(text=f"№{r['id']} · {r['client_name'] or 'без имени'} · #{r['tag']} · {STATUS_LABELS.get(r['status'], r['status'])}",
                 callback_data=ReqCb(req=r["id"]))
    nav = []
    if offset + PAGE < total:
        b.button(text="‹ Старее", callback_data=HistPage(offset=offset + PAGE)); nav.append(1)
    if offset > 0:
        b.button(text="Новее ›", callback_data=HistPage(offset=max(0, offset - PAGE))); nav.append(1)
    back_btn(b)
    b.adjust(1, *([1] * len(rows)), *([len(nav)] if nav else []), 1)
    await show(cb, f"<b>История заявок</b> · всего {total}", b)


@router.callback_query(Menu.filter(F.section == "find"), IsAdmin())
async def find_req(cb: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(FindReq.number)
    b = InlineKeyboardBuilder()
    back_btn(b, "hist", "Отмена")
    await show(cb, "Пришлите номер заявки:", b)


@router.message(FindReq.number, IsAdmin())
async def find_req_num(m: Message, db: DB, cfg: Config, state: FSMContext) -> None:
    num = (m.text or "").strip().lstrip("№#")
    if not num.isdigit() or not await db.get_request(int(num)):
        await m.answer("Заявка не найдена. Другой номер:")
        return
    await state.clear()
    await req_card(m, db, cfg, int(num))


@router.callback_query(ReqCb.filter(), IsAdmin())
async def req_open(cb: CallbackQuery, callback_data: ReqCb, db: DB, cfg: Config) -> None:
    await req_card(cb, db, cfg, callback_data.req)


async def req_card(target, db: DB, cfg: Config, req_id: int) -> None:
    r = await db.get_request(req_id)
    src = await db.get_chat(r["source_chat_id"])
    hist = await db.status_history(req_id)
    mgr = f'<a href="tg://user?id={r["manager_id"]}">{r["manager_id"]}</a>' if r["manager_id"] else "нет"
    lines = [
        f"<b>Заявка №{r['id']}</b>",
        f"Создана: {fmt_ts(r['created_at'], cfg)}",
        f"ФИО: {h(r['client_name'])}",
        f"Телефон: {h(r['phone'])}",
        f"Автомобиль: {h(r['car'])}",
        f"Перенос на: {h(r['resched_date'])}",
        f"Дата выдачи: {h(r['issue_date'])}",
        f"Комментарий: {h(r['comment'])}",
        f"Хештег: #{h(r['tag'])} → {h(r['partner_title'])}",
        f"Рабочий чат: {h(src['title'] if src else r['source_chat_id'])}",
        f"Менеджер (ID): {mgr}",
        f"Статус: <b>{STATUS_LABELS.get(r['status'], r['status'])}</b>",
        "", "<b>История статусов</b>",
    ]
    for s in hist:
        who = f" · ID {s['changed_by']}" if s["changed_by"] else ""
        lines.append(f"{fmt_ts(s['changed_at'], cfg)}: {STATUS_LABELS.get(s['status'], s['status'])}{who}")
    b = InlineKeyboardBuilder()
    back_btn(b, "hist", "‹ К истории")
    await show(target, "\n".join(lines), b)


# ---------------- статистика ----------------
@router.callback_query(Menu.filter(F.section == "stats"), IsAdmin())
async def stats(cb: CallbackQuery, db: DB, cfg: Config) -> None:
    now = datetime.now(cfg.tz)
    today = int(now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
    d7 = int((now - timedelta(days=7)).timestamp())
    d30 = int((now - timedelta(days=30)).timestamp())
    lines = [
        "<b>Статистика</b>",
        f"Сегодня: {await db.count_since(today)} · 7 дней: {await db.count_since(d7)} · "
        f"30 дней: {await db.count_since(d30)} · всего: {await db.count_since(0)}",
        "", "<b>По партнёрам (30 дней)</b>",
    ]
    lines += [f"#{h(r['k'])}: {r['n']}" for r in await db.group_count("tag", d30)] or ["нет данных"]
    lines += ["", "<b>По статусам (30 дней)</b>"]
    lines += [f"{STATUS_LABELS.get(r['k'], r['k'])}: {r['n']}" for r in await db.group_count("status", d30)] or ["нет данных"]
    lines += ["", "<b>Менеджеры, топ-10 (30 дней)</b>"]
    lines += [f'<a href="tg://user?id={r["k"]}">{r["k"]}</a>: {r["n"]}'
              for r in await db.group_count("manager_id", d30, 10) if r["k"]] or ["нет данных"]
    b = InlineKeyboardBuilder()
    b.button(text="🔄 Обновить", callback_data=Menu(section="stats"))
    back_btn(b)
    b.adjust(1)
    await show(cb, "\n".join(lines), b)


# ---------------- администраторы ----------------
@router.callback_query(Menu.filter(F.section == "admins"), IsAdmin())
async def admins_list(cb: CallbackQuery, db: DB, cfg: Config, state: FSMContext) -> None:
    await state.clear()
    lines = ["<b>Администраторы</b>",
             "💡 Админов может быть несколько. Человек пишет боту /start и получает свой ID. "
             "Нажмите «Добавить» и пришлите этот ID или перешлите любое его сообщение.", ""]
    lines += [f"👑 <code>{o}</code> (владелец, из .env)" for o in sorted(cfg.owner_ids)]
    b = InlineKeyboardBuilder()
    b.button(text="➕ Добавить", callback_data=AdminCb(action="add", user_id=0))
    for a in await db.list_admins():
        lines.append(f"👮 <code>{a['user_id']}</code>")
        b.button(text=f"✖️ Убрать {a['user_id']}", callback_data=AdminCb(action="rm", user_id=a["user_id"]))
    back_btn(b)
    b.adjust(1)
    await show(cb, "\n".join(lines), b)


@router.callback_query(AdminCb.filter(), IsAdmin())
async def admin_action(cb: CallbackQuery, callback_data: AdminCb, db: DB, cfg: Config, state: FSMContext) -> None:
    if callback_data.action == "add":
        await state.set_state(AddAdmin.user)
        b = InlineKeyboardBuilder()
        back_btn(b, "admins", "Отмена")
        await show(cb, "Пришлите Telegram ID нового администратора "
                       "(он может узнать его, написав боту /start) или перешлите его сообщение.", b)
        return
    await db.remove_admin(callback_data.user_id)
    try:
        await cb.bot.delete_my_commands(scope=BotCommandScopeChat(chat_id=callback_data.user_id))
    except TelegramAPIError:
        pass
    await admins_list(cb, db, cfg, state)


@router.message(AddAdmin.user, IsAdmin())
async def add_admin(m: Message, db: DB, cfg: Config, state: FSMContext) -> None:
    uid = None
    origin = m.forward_origin
    if origin is not None and getattr(origin, "sender_user", None):
        uid = origin.sender_user.id
    elif (m.text or "").strip().isdigit():
        uid = int(m.text.strip())
    if not uid:
        await m.answer("Не вижу ID (у пользователя может быть скрыта пересылка). Пришлите числовой ID:")
        return
    await db.add_admin(uid, m.from_user.id)
    await state.clear()
    await m.answer(f"Добавлен администратор <code>{uid}</code>", parse_mode="HTML")
    await set_admin_commands(m.bot, uid)
    await main_menu(m, db)


# ---------------- настройки ----------------
SETTINGS = {
    "strict_form": "Единая форма заявки (без неё не отправится)",
    "status_buttons": "Кнопки статусов под заявкой у партнёра",
    "notify_managers": "Сообщать менеджерам об изменении статуса",
}


@router.callback_query(Menu.filter(F.section == "settings"), IsAdmin())
async def settings_menu(cb: CallbackQuery, db: DB) -> None:
    b = InlineKeyboardBuilder()
    for key, label in SETTINGS.items():
        on = await db.get_setting(key) == "1"
        b.button(text=f"{'✅' if on else '▫️'} {label}", callback_data=SettingCb(key=key))
    strict = await db.get_setting("strict_form") == "1"
    required = (await db.get_setting("required_fields")).split(",")
    if strict:
        for key, title, _ in FORM_FIELDS:
            b.button(text=f"{'✅' if key in required else '▫️'} Обязательно: {title}", callback_data=SettingCb(key=f"req_{key}"))
    back_btn(b)
    b.adjust(1)
    await show(cb, "<b>Настройки</b>\n\n"
                   "<b>Единая форма</b>: заявка уходит, только если заполнены обязательные поля. Партнёру "
                   "передаются только поля формы, всё написанное вне её отбрасывается. Свой контакт менеджер может оставить в «Комментарии».\n\n"
                   "<b>Уведомления менеджерам</b> уходят ответом на заявку: "
                   "«Заявка №1058. Иван Иванов. Статус: получил автомобиль».", b)


@router.callback_query(SettingCb.filter(), IsAdmin())
async def setting_toggle(cb: CallbackQuery, callback_data: SettingCb, db: DB) -> None:
    key = callback_data.key
    if key in SETTINGS:
        cur = await db.get_setting(key)
        await db.set_setting(key, "0" if cur == "1" else "1")
    elif key.startswith("req_") and key[4:] in FIELD_TITLES:
        req = [x for x in (await db.get_setting("required_fields")).split(",") if x]
        req = [x for x in req if x != key[4:]] if key[4:] in req else req + [key[4:]]
        await db.set_setting("required_fields", ",".join(req))
    await settings_menu(cb, db)


# ---------------- выгрузка ----------------
@router.callback_query(Menu.filter(F.section == "export"), IsAdmin())
async def export_csv_cb(cb: CallbackQuery, db: DB, cfg: Config) -> None:
    await cb.answer()
    await export_csv(cb.message, db, cfg)


async def export_csv(m: Message, db: DB, cfg: Config) -> None:
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    w.writerow(["Номер", "Дата", "Рабочий чат", "ID менеджера", "ФИО", "Телефон", "Автомобиль", "Дата выдачи",
                "Комментарий", "Хештег", "Партнёр", "Статус", "Перенос на"])
    for r in await db.all_requests():
        w.writerow([r["id"], fmt_ts(r["created_at"], cfg), r["source_title"], r["manager_id"], r["client_name"],
                    r["phone"], r["car"], r["issue_date"], r["comment"], r["tag"], r["partner_title"],
                    STATUS_LABELS.get(r["status"], r["status"]), r["resched_date"]])
    data = ("﻿" + buf.getvalue()).encode("utf-8")  # BOM — чтобы Excel открыл кириллицу
    name = f"zayavki_{datetime.now(cfg.tz):%Y-%m-%d}.csv"
    await m.answer_document(BufferedInputFile(data, name), caption="Все заявки")


# ---------------- быстрые команды ----------------
HELP = f"""<b>Как работает бот</b>
Менеджер пишет заявку в рабочем чате и ставит хештег партнёра, например <code>#GRIFON</code>. Бот копирует её от своего имени в чат партнёра: без автора, @упоминаний и ссылок. Менеджеру приходит ответ «✅ Заявка №… отправлена».

<b>Подключить чат</b>
Добавьте бота в группу. Вопрос «что это за чат?» придёт сюда, в личку. Для чата партнёра сразу выберите или создайте хештег. В самой группе бот ничего не пишет.

<b>Форма заявки</b> (шаблон в рабочем чате: /template). Удобнее через форму: кнопка «📝 Новая заявка» в чате менеджеров (/form в чате или карточка чата в /chats)
<code>{FORM_TEMPLATE}</code>
Если обязательное поле не заполнено, бот ответит «❌ не отправлена», а менеджер исправляет это же сообщение, и заявка уходит сама.

<b>Команды</b>
/admin: панель управления
/chats: рабочие чаты, партнёры, новые чаты
/tags: хештеги: создать, переименовать, перепривязать, отключить
/history: последние заявки
/find 1058: карточка заявки с историей статусов
/stats: статистика по партнёрам, статусам, менеджерам
/export: все заявки в CSV (открывается в Excel)
/backup: копия базы файлом (автоматически каждый день в 03:00)
/cancel: выйти из любого шага

<b>Партнёры</b>
Под каждой заявкой у партнёра кнопки статусов. Уведомления менеджерам о смене статуса включаются в /admin, раздел «Настройки». При «Перенос даты» бот спросит у партнёра новую дату.

<b>Администраторы</b>
Их может быть сколько угодно. Человек пишет боту /start и получает свой ID, вы добавляете его в /admin, раздел «Администраторы».""" 


@router.message(Command("help"), IsAdmin())
async def help_cmd(m: Message) -> None:
    await m.answer(HELP, parse_mode="HTML")


@router.message(Command("chats"), IsAdmin())
async def chats_cmd(m: Message, db: DB, state: FSMContext) -> None:
    await state.clear()
    pending = await db.list_pending()
    b = InlineKeyboardBuilder()
    if pending:
        b.button(text=f"🆕 Новые чаты: {len(pending)}", callback_data=Menu(section="new"))
    b.button(text="📥 Рабочие чаты менеджеров", callback_data=Menu(section="src"))
    b.button(text="🤝 Чаты партнёров", callback_data=Menu(section="prt"))
    b.adjust(1)
    await show(m, "<b>Чаты</b>", b)


@router.message(Command("tags"), IsAdmin())
async def tags_cmd(m: Message, db: DB, state: FSMContext) -> None:
    await tags_list(m, db, state)


@router.message(Command("history"), IsAdmin())
async def history_cmd(m: Message, db: DB, cfg: Config, state: FSMContext) -> None:
    await state.clear()
    await hist_page(m, db, cfg, 0)


@router.message(Command("find"), IsAdmin())
async def find_cmd(m: Message, command: CommandObject, db: DB, cfg: Config, state: FSMContext) -> None:
    num = (command.args or "").strip().lstrip("№#")
    if num.isdigit() and await db.get_request(int(num)):
        await state.clear()
        await req_card(m, db, cfg, int(num))
        return
    await state.set_state(FindReq.number)
    await m.answer("Пришлите номер заявки:" if not num else "Заявка не найдена. Другой номер:")


@router.message(Command("stats"), IsAdmin())
async def stats_cmd(m: Message, db: DB, cfg: Config) -> None:
    await stats(m, db, cfg)


@router.callback_query(Menu.filter(F.section == "backup"), IsAdmin())
async def backup_cb(cb: CallbackQuery, db: DB, cfg: Config) -> None:
    await cb.answer("Делаю бэкап…")
    await send_backup(cb.bot, db, cfg, to=[cb.from_user.id])


@router.message(Command("backup"), IsAdmin())
async def backup_cmd(m: Message, db: DB, cfg: Config) -> None:
    await send_backup(m.bot, db, cfg, to=[m.from_user.id])


@router.message(Command("export"), IsAdmin())
async def export_cmd(m: Message, db: DB, cfg: Config) -> None:
    await export_csv(m, db, cfg)


async def set_admin_commands(bot: Bot, user_id: int) -> None:
    try:
        await bot.set_my_commands([BotCommand(command=c, description=d) for c, d in ADMIN_COMMANDS],
                                  scope=BotCommandScopeChat(chat_id=user_id))
    except TelegramAPIError:
        pass  # админ ещё не открывал бота — команды появятся после /start


# Любые прочие сообщения админа в личке при отсутствии сценария — подсказка
@router.message(StateFilter(None), IsAdmin())
async def fallback(m: Message) -> None:
    await m.answer("Панель: /admin · справка: /help")
