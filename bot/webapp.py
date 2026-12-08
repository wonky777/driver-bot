"""Мини-приложение «Новая заявка»: веб-сервер внутри бота."""
import logging
import os

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from aiogram.utils.web_app import WebAppInitData, safe_parse_webapp_init_data
from aiohttp import web

from .common import user_is_admin
from .config import Config
from .db import DB
from .handlers.routing import submit_from_app

log = logging.getLogger(__name__)
HTML = os.path.join(os.path.dirname(__file__), "webapp", "index.html")
MEMBER_STATUSES = {"creator", "administrator", "member", "restricted"}


class Denied(Exception):
    pass


async def _auth(request: web.Request) -> tuple[WebAppInitData, int, dict]:
    """Проверяет подпись Telegram и что человек состоит в рабочем чате менеджеров."""
    bot: Bot = request.app["bot"]
    db: DB = request.app["db"]
    cfg: Config = request.app["cfg"]
    try:
        body = await request.json()
        init = safe_parse_webapp_init_data(cfg.token, body.get("initData", ""))
    except Exception:
        raise Denied("Откройте форму из Telegram")
    src_raw = str(body.get("src") or init.start_param or "")
    if not src_raw.lstrip("-").isdigit():
        raise Denied("Откройте форму по кнопке «Новая заявка» в чате менеджеров")
    src = int(src_raw)
    chat = await db.get_chat(src)
    if not chat or chat["kind"] != "source" or not chat["active"]:
        raise Denied("Этот чат не подключён как рабочий")
    if not await user_is_admin(init.user.id, db, cfg):
        try:
            member = await bot.get_chat_member(src, init.user.id)
        except TelegramAPIError:
            raise Denied("Не удалось проверить доступ")
        if member.status not in MEMBER_STATUSES:
            raise Denied("Форма доступна только участникам чата менеджеров")
    return init, src, body


async def page(_: web.Request) -> web.FileResponse:
    return web.FileResponse(HTML, headers={"Cache-Control": "no-cache"})


async def api_init(request: web.Request) -> web.Response:
    db: DB = request.app["db"]
    try:
        _, src, _ = await _auth(request)
    except Denied as e:
        return web.json_response({"ok": False, "error": str(e)}, status=403)
    allowed = await db.allowed_tag_ids(src)
    partners = [
        {"id": t["id"], "name": t["display"]}
        for t in await db.list_tags()
        if t["active"] and t["chat_id"] and t["chat_active"] and (not allowed or t["id"] in allowed)
    ]
    required = [x for x in (await db.get_setting("required_fields")).split(",") if x]
    chat = await db.get_chat(src)
    return web.json_response({"ok": True, "partners": partners, "required": required, "chat": chat["title"]})


async def api_submit(request: web.Request) -> web.Response:
    try:
        init, src, body = await _auth(request)
    except Denied as e:
        return web.json_response({"ok": False, "error": str(e)}, status=403)
    form = body.get("form") or {}
    if not isinstance(form, dict) or not str(body.get("tag_id", "")).isdigit():
        return web.json_response({"ok": False, "error": "Выберите партнёра"}, status=400)
    name = " ".join(x for x in (init.user.first_name, init.user.last_name) if x)
    ok, text, req_id = await submit_from_app(
        request.app["bot"], request.app["db"], source_chat_id=src, user_id=init.user.id, user_name=name,
        form={k: str(v) for k, v in form.items()}, tag_id=int(body["tag_id"]),
    )
    return web.json_response({"ok": ok, "message": text, "id": req_id}, status=200 if ok else 400)


async def health(_: web.Request) -> web.Response:
    return web.Response(text="ok")


def make_app(bot: Bot, db: DB, cfg: Config) -> web.Application:
    app = web.Application(client_max_size=64 * 1024)
    app["bot"], app["db"], app["cfg"] = bot, db, cfg
    app.router.add_get("/", page)
    app.router.add_get("/app", page)
    app.router.add_post("/api/init", api_init)
    app.router.add_post("/api/submit", api_submit)
    app.router.add_get("/health", health)
    return app
