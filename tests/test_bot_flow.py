"""Сквозные тесты через настоящий Dispatcher и подменённую сессию Telegram API."""
import asyncio
import itertools
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from aiogram import Bot, Dispatcher
from aiogram.client.session.base import BaseSession
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.methods import (
    AnswerCallbackQuery, CopyMessage, EditMessageReplyMarkup, EditMessageText, SendMediaGroup, SendMessage,
)
from aiogram.types import CallbackQuery, Chat, Message, MessageId, PhotoSize, Update, User

from bot.common import StatusCb
from bot.config import Config
from bot.db import DB
from bot.handlers import admin, groups, routing, status

OWNER, MANAGER, PARTNER_USER = 111, 222, 333
SRC, GRIFON, ROOLIM = -1001, -2001, -2002
ids = itertools.count(1)


class FakeSession(BaseSession):
    def __init__(self):
        super().__init__()
        self.calls = []
        self.mid = itertools.count(5000)

    def _msg(self, chat_id):
        return Message(message_id=next(self.mid), date=datetime.now(), chat=Chat(id=chat_id, type="supergroup"))

    async def make_request(self, bot, method, timeout=None):
        self.calls.append(method)
        if isinstance(method, SendMessage):
            return self._msg(method.chat_id)
        if isinstance(method, CopyMessage):
            return MessageId(message_id=next(self.mid))
        if isinstance(method, SendMediaGroup):
            return [self._msg(method.chat_id) for _ in method.media]
        if isinstance(method, (EditMessageReplyMarkup, EditMessageText)):
            return True
        return True

    async def close(self):
        pass

    async def stream_content(self, *a, **k):
        yield b""


def sent(session, cls):
    return [c for c in session.calls if isinstance(c, cls)]


@pytest.fixture
async def env(tmp_path):
    cfg = Config(token="42:TEST", owner_ids=frozenset({OWNER}), db_path=str(tmp_path / "t.db"),
                 request_id_start=1058, album_wait=0.2, tz=ZoneInfo("Europe/Moscow"))
    db = DB(cfg.db_path)
    await db.connect(cfg.request_id_start)
    session = FakeSession()
    bot = Bot(cfg.token, session=session)
    dp = Dispatcher(storage=MemoryStorage(), db=db, cfg=cfg)
    for r in (status.router, groups.router, admin.router, routing.router):
        r._parent_router = None
    dp.include_routers(status.router, groups.router, admin.router, routing.router)
    await db.upsert_chat(SRC, "Менеджеры", "source")
    await db.upsert_chat(GRIFON, "ГРИФОН заявки", "partner")
    await db.upsert_chat(ROOLIM, "ROOLIM", "partner")
    await db.bind_tag_by_name("grifon", "GRIFON", GRIFON)
    await db.bind_tag_by_name("roolim", "ROOLIM", ROOLIM)
    await db.set_setting("strict_form", "0")  # старые тесты — свободный текст; форма проверяется отдельно
    yield bot, dp, db, session
    await db.close()


def gmsg(text=None, chat=SRC, user=MANAGER, caption=None, photo=False, album=None):
    return Message(
        message_id=next(ids), date=datetime.now(), chat=Chat(id=chat, type="supergroup", title="x"),
        from_user=User(id=user, is_bot=False, first_name="Максим", username="manager_max"),
        text=text, caption=caption, media_group_id=album,
        photo=[PhotoSize(file_id=f"ph{next(ids)}", file_unique_id="u", width=1, height=1)] if photo else None,
    )


async def feed(bot, dp, **kw):
    await dp.feed_update(bot, Update(update_id=next(ids), **kw))


MSG = "Иван Иванов\nТелефон: +7 999 123-45-67\nАвто: TENET T7\nПриедет завтра в 12:00 @manager_max\n#grifon"


async def test_text_routed_anonymously(env):
    bot, dp, db, s = env
    await feed(bot, dp, message=gmsg(MSG))
    out = sent(s, SendMessage)
    to_partner = [c for c in out if c.chat_id == GRIFON][0]
    assert to_partner.text.startswith("Заявка №1058\n\nИван Иванов")
    assert "#grifon" not in to_partner.text and "@manager_max" not in to_partner.text
    assert to_partner.reply_markup is not None
    confirm = [c for c in out if c.chat_id == SRC][0]
    assert "№1058" in confirm.text and "#GRIFON" in confirm.text
    r = await db.get_request(1058)
    assert (r["manager_id"], r["client_name"], r["phone"]) == (MANAGER, "Иван Иванов", "+7 999 123-45-67")
    assert not sent(s, CopyMessage)  # никакой пересылки с автором


async def test_no_tag_or_unknown_tag_ignored(env):
    bot, dp, db, s = env
    await feed(bot, dp, message=gmsg("просто болтаем #неизвестный"))
    await feed(bot, dp, message=gmsg("#GRIFON в чате партнёра", chat=GRIFON, user=PARTNER_USER))
    assert s.calls == [] and await db.count_requests() == 0


async def test_two_tags_two_partners(env):
    bot, dp, db, s = env
    await feed(bot, dp, message=gmsg("Пётр Петров\n#GRIFON #Roolim"))
    chats = {c.chat_id for c in sent(s, SendMessage)}
    assert {GRIFON, ROOLIM, SRC} <= chats and await db.count_requests() == 2


async def test_disabled_partner_and_routes(env):
    bot, dp, db, s = env
    await db.set_chat_active(ROOLIM, False)
    roolim = await db.get_tag_by_name("roolim")
    await db.toggle_route(SRC, roolim["id"])  # из SRC разрешён только ROOLIM → GRIFON запрещён
    await feed(bot, dp, message=gmsg("Пётр\n#GRIFON #ROOLIM"))
    msgs = sent(s, SendMessage)
    assert len(msgs) == 1 and msgs[0].chat_id == SRC
    assert "⛔️" in msgs[0].text and "⏸" in msgs[0].text


async def test_photo_with_caption_copied(env):
    bot, dp, db, s = env
    await feed(bot, dp, message=gmsg(caption="Иван\n#ГРИФОН".replace("ГРИФОН", "grifon"), photo=True))
    cp = sent(s, CopyMessage)[0]
    assert cp.chat_id == GRIFON and cp.caption == "Заявка №1058\n\nИван"


async def test_album(env):
    bot, dp, db, s = env
    parts = [gmsg(caption="Сидоров Сидор\n#grifon", photo=True, album="A1"),
             gmsg(photo=True, album="A1"), gmsg(photo=True, album="A1")]
    await asyncio.gather(*(feed(bot, dp, message=p) for p in parts))
    mg = sent(s, SendMediaGroup)
    assert len(mg) == 1 and len(mg[0].media) == 3 and mg[0].media[0].caption.startswith("Заявка №1058")
    assert await db.count_requests() == 1


async def test_status_button_and_notify(env):
    bot, dp, db, s = env
    await feed(bot, dp, message=gmsg(MSG))
    r = await db.get_request(1058)
    pm = Message(message_id=r["partner_message_id"], date=datetime.now(), chat=Chat(id=GRIFON, type="supergroup"))

    def press(code):
        return CallbackQuery(id=str(next(ids)), chat_instance="ci", message=pm,
                             from_user=User(id=PARTNER_USER, is_bot=False, first_name="P"),
                             data=StatusCb(req=1058, code=code).pack())

    await feed(bot, dp, callback_query=press("accepted"))
    assert (await db.get_request(1058))["status"] == "accepted"
    n_before = len(sent(s, SendMessage))
    assert n_before == 2  # уведомления менеджерам выключены по умолчанию

    await db.set_setting("notify_managers", "1")
    await feed(bot, dp, callback_query=press("got_car"))
    note = sent(s, SendMessage)[-1]
    assert note.chat_id == SRC and note.text == "Заявка №1058. Иван Иванов. Статус: получил автомобиль"
    assert note.reply_parameters.message_id == r["source_message_id"]
    assert [h["status"] for h in await db.status_history(1058)] == ["new", "accepted", "got_car"]


async def test_group_commands_admin_only(env):
    bot, dp, db, s = env
    new_chat = -3001
    await feed(bot, dp, message=gmsg("/partner", chat=new_chat, user=MANAGER))
    assert await db.get_chat(new_chat) is None
    await feed(bot, dp, message=gmsg("/partner", chat=new_chat, user=OWNER))
    await feed(bot, dp, message=gmsg("/tag LevelUp", chat=new_chat, user=OWNER))
    t = await db.get_tag_by_name("levelup")
    assert t["chat_id"] == new_chat and t["display"] == "LEVELUP"
    await feed(bot, dp, message=gmsg("Анна\n#LEVELUP"))
    assert any(c.chat_id == new_chat for c in sent(s, SendMessage))


async def test_admin_panel_private(env):
    bot, dp, db, s = env
    pm = Message(message_id=next(ids), date=datetime.now(), chat=Chat(id=OWNER, type="private"),
                 from_user=User(id=OWNER, is_bot=False, first_name="A"), text="/admin")
    await feed(bot, dp, message=pm)
    assert "Панель управления" in sent(s, SendMessage)[-1].text
    guest = pm.model_copy(update={"chat": Chat(id=MANAGER, type="private"),
                                  "from_user": User(id=MANAGER, is_bot=False, first_name="M"), "text": "/start"})
    await feed(bot, dp, message=guest)
    assert "Ваш Telegram ID: <code>222</code>" in sent(s, SendMessage)[-1].text
    n = len(s.calls)
    await feed(bot, dp, message=guest.model_copy(update={"text": "/admin"}))
    assert len(s.calls) == n  # не-админу панель не открывается
    for section in ("src", "prt", "tags", "hist", "stats", "admins", "settings"):
        cb = CallbackQuery(id=str(next(ids)), chat_instance="c", data=f"m:{section}",
                           from_user=User(id=OWNER, is_bot=False, first_name="A"), message=pm)
        await feed(bot, dp, callback_query=cb)
    assert len(sent(s, EditMessageText)) == 7


async def test_history_card_export_and_add_tag(env):
    bot, dp, db, s = env
    for i in range(12):
        await feed(bot, dp, message=gmsg(f"Клиент {i}\n#grifon"))
    owner = User(id=OWNER, is_bot=False, first_name="A")
    pm = Message(message_id=next(ids), date=datetime.now(), chat=Chat(id=OWNER, type="private"), from_user=owner, text="x")

    async def click(data):
        await feed(bot, dp, callback_query=CallbackQuery(id=str(next(ids)), chat_instance="c", data=data,
                                                         from_user=owner, message=pm))
    await click("m:hist")
    await click("hp:10")
    await click("q:1060")
    card = sent(s, EditMessageText)[-1].text
    assert "Заявка №1060" in card and "Клиент 2" in card and "Новая" in card
    await click("m:export")
    from aiogram.methods import SendDocument
    assert sent(s, SendDocument)
    # добавление хештега через панель
    await click("t:new:0")
    await feed(bot, dp, message=pm.model_copy(update={"text": "#ЛевелАп", "message_id": next(ids)}))
    await click(f"tb:0:{ROOLIM}")
    t = await db.get_tag_by_name("левелап")
    assert t["chat_id"] == ROOLIM and t["display"] == "ЛЕВЕЛАП"


async def test_connect_chat_silently_via_dm(env):
    from aiogram.types import ChatMemberMember, ChatMemberLeft, ChatMemberUpdated
    bot, dp, db, s = env
    new_chat = -4001
    owner = User(id=OWNER, is_bot=False, first_name="A")
    me = User(id=42, is_bot=True, first_name="bot")
    ev = ChatMemberUpdated(chat=Chat(id=new_chat, type="supergroup", title="ЛЕВЕЛ АП"), from_user=owner,
                           date=datetime.now(), old_chat_member=ChatMemberLeft(user=me),
                           new_chat_member=ChatMemberMember(user=me))
    await feed(bot, dp, my_chat_member=ev)
    q = sent(s, SendMessage)[-1]
    assert q.chat_id == OWNER and "ЛЕВЕЛ АП" in q.text  # вопрос ушёл в личку, не в группу
    assert (await db.get_pending(new_chat))["title"] == "ЛЕВЕЛ АП"

    pm = Message(message_id=next(ids), date=datetime.now(), chat=Chat(id=OWNER, type="private"), from_user=owner, text="x")

    async def click(data):
        await feed(bot, dp, callback_query=CallbackQuery(id=str(next(ids)), chat_instance="c", data=data,
                                                         from_user=owner, message=pm))
    await click(f"reg:partner:{new_chat}")
    assert (await db.get_chat(new_chat))["kind"] == "partner" and not await db.get_pending(new_chat)
    assert "Какие хештеги" in sent(s, EditMessageText)[-1].text
    await click(f"c:newtag:{new_chat}")
    await feed(bot, dp, message=pm.model_copy(update={"text": "LevelUp", "message_id": next(ids)}))
    assert (await db.get_tag_by_name("levelup"))["chat_id"] == new_chat
    # перепривязка существующего тега кнопкой
    roolim = await db.get_tag_by_name("roolim")
    await click(f"ct:{new_chat}:{roolim['id']}")
    assert (await db.get_tag_by_name("roolim"))["chat_id"] == new_chat
    assert not any(getattr(c, "chat_id", None) == new_chat for c in s.calls)  # в группу — ни слова


async def test_group_command_hidden_and_answered_in_dm(env):
    from aiogram.methods import DeleteMessage
    bot, dp, db, s = env
    await feed(bot, dp, message=gmsg("/partner", chat=-5001, user=OWNER))
    assert sent(s, DeleteMessage) and sent(s, SendMessage)[-1].chat_id == OWNER


async def test_quick_commands(env):
    bot, dp, db, s = env
    await feed(bot, dp, message=gmsg(MSG))
    owner = User(id=OWNER, is_bot=False, first_name="A")

    async def cmd(text):
        await feed(bot, dp, message=Message(message_id=next(ids), date=datetime.now(), text=text,
                                            chat=Chat(id=OWNER, type="private"), from_user=owner))
        return sent(s, SendMessage)[-1].text
    assert "/find 1058" in await cmd("/help")
    assert "Заявка №1058" in await cmd("/find 1058")
    assert "Статистика" in await cmd("/stats")
    assert "Хештеги" in await cmd("/tags")
    assert "История" in await cmd("/history")
    assert "Чаты" in await cmd("/chats")


FORM = """ФИО: Иван Иванов
Телефон: +7 999 123-45-67
Автомобиль: TENET T7
Комментарий: готов выйти сразу
мой тг @manager_max
#GRIFON"""


async def test_strict_form_reject_then_edit(env):
    from aiogram.methods import DeleteMessage, EditMessageText
    bot, dp, db, s = env
    await db.set_setting("strict_form", "1")
    bad = gmsg("ФИО: Иван Иванов\nАвтомобиль: TENET T7\n#GRIFON")
    await feed(bot, dp, message=bad)
    rej = sent(s, SendMessage)[-1]
    assert rej.chat_id == SRC and "не отправлена" in rej.text and "Телефон" in rej.text
    assert await db.count_requests() == 0 and not any(c.chat_id == GRIFON for c in sent(s, SendMessage))
    # та же ошибка при повторной правке — не плодим сообщений
    await feed(bot, dp, edited_message=bad.model_copy(update={"text": bad.text + " "}))
    n_rej = len([c for c in sent(s, SendMessage) if c.chat_id == SRC])
    assert n_rej == 1
    # менеджер исправил сообщение — заявка ушла, ошибка удалена
    await feed(bot, dp, edited_message=bad.model_copy(update={"text": FORM}))
    to_p = [c for c in sent(s, SendMessage) if c.chat_id == GRIFON][0]
    assert to_p.text == ("Заявка №1058\n\nФИО: Иван Иванов\nТелефон: +7 999 123-45-67\n"
                         "Автомобиль: TENET T7\nКомментарий: готов выйти сразу\nмой тг @manager_max")
    assert sent(s, DeleteMessage)
    r = await db.get_request(1058)
    assert (r["car"], r["comment"]) == ("TENET T7", "готов выйти сразу\nмой тг @manager_max")
    # повторная правка уже отправленной заявки — без дублей
    await feed(bot, dp, edited_message=bad.model_copy(update={"text": FORM + " ок"}))
    assert await db.count_requests() == 1


async def test_strict_form_drops_text_outside_form(env):
    bot, dp, db, s = env
    await db.set_setting("strict_form", "1")
    await feed(bot, dp, message=gmsg("Привет, это Максим, мой номер 89990001122\n" + FORM))
    to_p = [c for c in sent(s, SendMessage) if c.chat_id == GRIFON][0]
    assert "Максим" not in to_p.text and "89990001122" not in to_p.text


async def test_required_fields_setting_and_backup(env, tmp_path):
    from aiogram.methods import SendDocument
    from bot.backup import make_backup, send_backup
    bot, dp, db, s = env
    await db.set_setting("strict_form", "1")
    await db.set_setting("required_fields", "name,phone,issue_date")
    await feed(bot, dp, message=gmsg(FORM))
    assert "Дата выдачи" in sent(s, SendMessage)[-1].text and await db.count_requests() == 0
    cfg = dp["cfg"]
    path = await send_backup(bot, db, cfg)
    import aiosqlite, os
    assert os.path.exists(path) and sent(s, SendDocument)[-1].chat_id == OWNER
    async with aiosqlite.connect(path) as c:
        assert (await (await c.execute("SELECT value FROM settings WHERE key='required_fields'")).fetchone())[0] == "name,phone,issue_date"


async def test_contacts_only_in_comment(env):
    bot, dp, db, s = env
    await db.set_setting("strict_form", "1")
    await feed(bot, dp, message=gmsg("ФИО: Иван @manager_max\nТелефон: +79991234567\nКомментарий: пишите @manager_max\n#grifon"))
    t = [c for c in sent(s, SendMessage) if c.chat_id == GRIFON][0].text
    assert "ФИО: Иван\n" in t and "Комментарий: пишите @manager_max" in t


async def test_resched_asks_date(env):
    bot, dp, db, s = env
    await db.set_setting("notify_managers", "1")
    await feed(bot, dp, message=gmsg(MSG))
    r = await db.get_request(1058)
    pm = Message(message_id=r["partner_message_id"], date=datetime.now(), chat=Chat(id=GRIFON, type="supergroup"))
    await feed(bot, dp, callback_query=CallbackQuery(id="x1", chat_instance="ci", message=pm, data=StatusCb(req=1058, code="resched").pack(),
                                                     from_user=User(id=PARTNER_USER, is_bot=False, first_name="P")))
    ask = sent(s, SendMessage)[-1]
    assert ask.chat_id == GRIFON and ask.text.startswith("📅 Заявка №1058")
    assert not any(c.chat_id == SRC and "Перенос" in (c.text or "") for c in sent(s, SendMessage))
    ask_msg = Message(message_id=9999, date=datetime.now(), chat=Chat(id=GRIFON, type="supergroup"),
                      from_user=User(id=42, is_bot=True, first_name="bot"), text=ask.text)
    reply = gmsg("18 декабря", chat=GRIFON, user=PARTNER_USER).model_copy(update={"reply_to_message": ask_msg})
    await feed(bot, dp, message=reply)
    assert (await db.get_request(1058))["resched_date"] == "18 декабря"
    note = sent(s, SendMessage)[-1]
    assert note.chat_id == SRC and note.text == "Заявка №1058. Иван Иванов. Перенос на 18 декабря"
