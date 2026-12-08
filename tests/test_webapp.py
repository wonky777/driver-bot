"""Мини-приложение: подпись Telegram, доступ только участникам чата менеджеров, отправка заявки."""
import hashlib
import hmac
import json
import time
from urllib.parse import urlencode

import pytest
from aiogram.methods import GetChatMember, SendMessage
from aiogram.types import ChatMemberLeft, ChatMemberMember, User
from aiohttp.test_utils import TestClient, TestServer

from bot.webapp import make_app
from test_bot_flow import GRIFON, MANAGER, OWNER, SRC, FakeSession, env, sent  # noqa: F401

TOKEN = "42:TEST"


def init_data(user_id: int, token: str = TOKEN, start_param: str | None = None) -> str:
    fields = {"auth_date": str(int(time.time())), "query_id": "q",
              "user": json.dumps({"id": user_id, "first_name": "Даша", "is_bot": False})}
    if start_param:
        fields["start_param"] = start_param
    dcs = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    fields["hash"] = hmac.new(secret, dcs.encode(), hashlib.sha256).hexdigest()
    return urlencode(fields)


@pytest.fixture
async def client(env):
    bot, dp, db, s = env
    status = {"value": "member"}
    orig = s.make_request

    async def make_request(bot_, method, timeout=None):
        if isinstance(method, GetChatMember):
            s.calls.append(method)
            u = User(id=method.user_id, is_bot=False, first_name="x")
            return ChatMemberMember(user=u) if status["value"] == "member" else ChatMemberLeft(user=u)
        return await orig(bot_, method, timeout)
    s.make_request = make_request
    c = TestClient(TestServer(make_app(bot, db, dp["cfg"])))
    await c.start_server()
    yield c, db, s, status
    await c.close()


async def test_page_served(client):
    c, *_ = client
    r = await c.get("/app?src=1")
    assert r.status == 200 and "Новая заявка" in await r.text()


async def test_bad_signature_rejected(client):
    c, *_ = client
    r = await c.post("/api/init", json={"initData": init_data(MANAGER, token="1:WRONG"), "src": SRC})
    assert r.status == 403


async def test_non_member_rejected(client):
    c, db, s, status = client
    status["value"] = "left"
    r = await c.post("/api/init", json={"initData": init_data(MANAGER), "src": SRC})
    assert r.status == 403 and "только участникам" in (await r.json())["error"]


async def test_init_and_submit(client):
    c, db, s, status = client
    r = await (await c.post("/api/init", json={"initData": init_data(MANAGER), "src": SRC})).json()
    assert r["ok"] and {p["name"] for p in r["partners"]} == {"GRIFON", "ROOLIM"} and r["required"] == ["name", "phone"]
    grifon = next(p["id"] for p in r["partners"] if p["name"] == "GRIFON")
    # без телефона — отказ
    bad = await c.post("/api/submit", json={"initData": init_data(MANAGER), "src": SRC, "tag_id": grifon,
                                            "form": {"name": "Иван"}})
    assert bad.status == 400 and "Телефон" in (await bad.json())["message"]
    form = {"name": "Иван Иванов @manager_max", "phone": "+7 (999) 123-45-67", "car": "TENET T7",
            "issue_date": "15 декабря 2026", "comment": "звоните мне @manager_max"}
    ok = await (await c.post("/api/submit", json={"initData": init_data(MANAGER, start_param=str(SRC)),
                                                  "tag_id": grifon, "form": form})).json()
    assert ok["ok"] and ok["id"] == 1058
    to_p = [m for m in sent(s, SendMessage) if m.chat_id == GRIFON][-1]
    assert to_p.text == ("📋 Заявка №1058\n\n👤 Иван Иванов\n📞 +7 (999) 123-45-67\n🚗 TENET T7\n"
                         "📅 Дата выдачи: 15 декабря 2026\n💬 звоните мне @manager_max")
    assert to_p.reply_markup is not None
    note = [m for m in sent(s, SendMessage) if m.chat_id == SRC][-1]
    assert "Заявка №1058 отправлена в #GRIFON" in note.text and "Оформил(а): Даша" in note.text
    req = await db.get_request(1058)
    assert req["manager_id"] == MANAGER and req["source_message_id"] > 0 and req["issue_date"] == "15 декабря 2026"


async def test_admin_skips_membership_and_routes_respected(client):
    c, db, s, status = client
    status["value"] = "left"
    roolim = await db.get_tag_by_name("roolim")
    await db.toggle_route(SRC, roolim["id"])
    r = await (await c.post("/api/init", json={"initData": init_data(OWNER), "src": SRC})).json()
    assert r["ok"] and [p["name"] for p in r["partners"]] == ["ROOLIM"]
