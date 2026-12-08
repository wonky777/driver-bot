"""Общие фильтры, callback-данные, статусы и клавиатуры."""
from datetime import datetime
from html import escape

from aiogram.filters import Filter
from aiogram.filters.callback_data import CallbackData
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from .config import Config
from .db import DB

STATUSES: dict[str, str] = {
    "accepted": "Принят в работу",
    "arrived": "Пришёл",
    "no_show": "Не пришёл",
    "resched": "Перенос даты",
    "refused": "Отказ",
    "got_car": "Получил автомобиль",
}
STATUS_LABELS = {"new": "Новая", "failed": "Не доставлена", **STATUSES}


def h(value) -> str:
    return escape(str(value)) if value is not None else "нет"


def fmt_ts(ts: int, cfg: Config) -> str:
    return datetime.fromtimestamp(ts, cfg.tz).strftime("%d.%m.%Y %H:%M")


async def user_is_admin(user_id: int, db: DB, cfg: Config) -> bool:
    return user_id in cfg.owner_ids or await db.is_admin(user_id)


class IsAdmin(Filter):
    async def __call__(self, event: Message | CallbackQuery, db: DB, cfg: Config) -> bool:
        return bool(event.from_user) and await user_is_admin(event.from_user.id, db, cfg)


# ---------- callback-данные ----------
class StatusCb(CallbackData, prefix="st"):
    req: int
    code: str


class RegisterCb(CallbackData, prefix="reg"):
    kind: str  # source | partner | no
    chat_id: int


class ChatTag(CallbackData, prefix="ct"):
    chat_id: int
    tag_id: int


class Menu(CallbackData, prefix="m"):
    section: str


class ChatCb(CallbackData, prefix="c"):
    action: str
    chat_id: int


class RouteCb(CallbackData, prefix="r"):
    chat_id: int
    tag_id: int


class TagCb(CallbackData, prefix="t"):
    action: str
    tag_id: int


class TagBind(CallbackData, prefix="tb"):
    tag_id: int  # 0 — новый хештег (имя лежит в FSM)
    chat_id: int


class AdminCb(CallbackData, prefix="a"):
    action: str
    user_id: int


class ReqCb(CallbackData, prefix="q"):
    req: int


class HistPage(CallbackData, prefix="hp"):
    offset: int


class SettingCb(CallbackData, prefix="s"):
    key: str


def status_kb(req_id: int, current: str) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    for code, label in STATUSES.items():
        b.button(text=("✅ " if code == current else "") + label, callback_data=StatusCb(req=req_id, code=code))
    b.adjust(2)
    return b.as_markup()


def back_btn(b: InlineKeyboardBuilder, section: str = "main", text: str = "‹ Назад") -> None:
    b.button(text=text, callback_data=Menu(section=section))


def register_kb(chat_id: int) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(text="📥 Рабочий чат менеджеров", callback_data=RegisterCb(kind="source", chat_id=chat_id))
    b.button(text="🤝 Чат партнёра", callback_data=RegisterCb(kind="partner", chat_id=chat_id))
    b.button(text="Не подключать", callback_data=RegisterCb(kind="no", chat_id=chat_id))
    b.adjust(1)
    return b.as_markup()


ADMIN_COMMANDS = [
    ("admin", "Панель управления"),
    ("chats", "Чаты: менеджеры, партнёры, новые"),
    ("tags", "Хештеги и привязка к партнёрам"),
    ("history", "Последние заявки"),
    ("find", "Найти заявку: /find 1058"),
    ("stats", "Статистика"),
    ("export", "Выгрузить заявки в CSV"),
    ("backup", "Бэкап базы файлом"),
    ("template", "Шаблон заявки"),
    ("help", "Как пользоваться ботом"),
]
