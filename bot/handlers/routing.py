"""Главная логика: сообщение с хештегом в рабочем чате → анонимная копия в чат партнёра."""
import asyncio
import logging

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.types import (
    InputMediaAudio, InputMediaDocument, InputMediaPhoto, InputMediaVideo, Message, ReplyParameters,
)

from ..common import status_kb
from ..config import Config
from ..db import DB
from collections import OrderedDict

from ..parsing import (
    FIELD_KEYS, FORM_TEMPLATE, strip_tags, clean_text, extract_fields, extract_tags, form_problems, parse_form, render_form, truncate,
)

log = logging.getLogger(__name__)
router = Router(name="routing")

_albums: dict[str, list[Message]] = {}
_recent_albums: "OrderedDict[tuple[int, int], list[Message]]" = OrderedDict()  # для правок подписи альбома
_errors: dict[tuple[int, int], int] = {}  # (чат, сообщение) → id ответа «не отправлена»

GROUPS = F.chat.type.in_({"group", "supergroup"})


@router.edited_message(GROUPS)
async def on_edited(m: Message, bot: Bot, db: DB) -> None:
    """Менеджер исправил заявку (дописал тег или поле) — пробуем отправить, если ещё не ушла."""
    msgs = [m]
    if m.media_group_id and (album := _recent_albums.get((m.chat.id, m.message_id))):
        msgs = [m if x.message_id == m.message_id else x for x in album]
    await process(msgs, bot, db)


@router.message(GROUPS)
async def on_group_message(m: Message, bot: Bot, db: DB, cfg: Config) -> None:
    if (m.text or "").startswith("/"):
        return
    if m.media_group_id:
        key = f"{m.chat.id}:{m.media_group_id}"
        if key in _albums:
            _albums[key].append(m)
            return
        _albums[key] = [m]
        await asyncio.sleep(cfg.album_wait)  # ждём остальные части альбома
        msgs = sorted(_albums.pop(key), key=lambda x: x.message_id)
        for x in msgs:
            _recent_albums[(x.chat.id, x.message_id)] = msgs
        while len(_recent_albums) > 1000:
            _recent_albums.popitem(last=False)
        await process(msgs, bot, db)
    else:
        await process([m], bot, db)


async def process(msgs: list[Message], bot: Bot, db: DB) -> None:
    first = msgs[0]
    chat = await db.get_chat(first.chat.id)
    if not chat or chat["kind"] != "source" or not chat["active"]:
        return
    carrier = next((x for x in msgs if x.text or x.caption), None)
    if not carrier:
        return
    raw = carrier.text or carrier.caption
    tags = await db.find_tags(extract_tags(raw))
    if not tags:
        return  # нет зарегистрированных хештегов — игнорируем
    if await db.was_sent(first.chat.id, carrier.message_id):
        return  # уже отправлена (например, повторная правка)

    allowed = await db.allowed_tag_ids(chat["chat_id"])
    cleaned = clean_text(raw, [t["name"] for t in tags])
    key = (first.chat.id, carrier.message_id)
    fields: dict[str, str | None] = {}
    if await db.get_setting("strict_form") == "1":
        # контакты менеджер может оставить только в «Комментарии»; в остальных полях их вычищаем
        form = parse_form(strip_tags(raw, [t["name"] for t in tags]))
        form = {k: (v if k == "comment" else clean_text(v, [])) for k, v in form.items()}
        form = {k: v for k, v in form.items() if v}
        required = [x for x in (await db.get_setting("required_fields")).split(",") if x]
        if problems := form_problems(form, required):
            await _reject(bot, first.chat.id, carrier.message_id, problems)
            return
        body = render_form(form)  # партнёру уходят только поля формы, всё лишнее отбрасывается
        client, phone = form.get("name"), form.get("phone")
        fields = {"car": form.get("car"), "issue_date": form.get("issue_date"), "comment": form.get("comment")}
    else:
        body = cleaned
        client, phone = extract_fields(cleaned)
    if old := _errors.pop(key, None):
        try:
            await bot.delete_message(first.chat.id, old)
        except TelegramAPIError:
            pass
    manager_id = carrier.from_user.id if carrier.from_user else None
    with_buttons = await db.get_setting("status_buttons") == "1"

    lines = []
    for t in tags:
        label = f"#{t['display']}"
        if allowed and t["id"] not in allowed:
            lines.append(f"⛔️ {label}: из этого чата отправка партнёру не разрешена")
            continue
        if not t["active"] or not t["chat_id"] or not t["chat_active"] or t["chat_kind"] != "partner":
            lines.append(f"⏸ {label}: партнёр временно отключён, заявка не отправлена")
            continue
        req_id = await db.create_request(
            source_chat_id=first.chat.id, source_message_id=carrier.message_id, manager_id=manager_id,
            client_name=client, phone=phone, tag=t["display"], partner_chat_id=t["chat_id"], **fields,
        )
        try:
            pmid = await deliver(bot, msgs, t["chat_id"], req_id, body, with_buttons)
        except TelegramAPIError as e:
            log.warning("Не удалось отправить заявку %s в %s: %s", req_id, t["chat_id"], e)
            await db.set_status(req_id, "failed", None)
            lines.append(f"⚠️ {label}: не удалось отправить (бот удалён из чата партнёра?). Сообщите администратору")
            continue
        await db.set_partner_message(req_id, pmid)
        lines.append(f"✅ Заявка №{req_id} отправлена в {label}")

    await bot.send_message(
        first.chat.id, "\n".join(lines),
        reply_parameters=ReplyParameters(message_id=carrier.message_id, allow_sending_without_reply=True),
    )


async def submit_from_app(bot: Bot, db: DB, *, source_chat_id: int, user_id: int, user_name: str,
                          form: dict[str, str], tag_id: int) -> tuple[bool, str, int | None]:
    """Заявка из мини-приложения. Возвращает (успех, текст для формы, номер заявки)."""
    chat = await db.get_chat(source_chat_id)
    if not chat or chat["kind"] != "source" or not chat["active"]:
        return False, "Этот чат не подключён как рабочий.", None
    t = await db.get_tag(tag_id)
    if not t:
        return False, "Партнёр не найден.", None
    allowed = await db.allowed_tag_ids(source_chat_id)
    if allowed and tag_id not in allowed:
        return False, "Из этого чата отправлять этому партнёру нельзя.", None
    partner = await db.get_chat(t["chat_id"]) if t["chat_id"] else None
    if not t["active"] or not partner or not partner["active"] or partner["kind"] != "partner":
        return False, "Партнёр временно отключён.", None
    form = {k: (v.strip() if k == "comment" else clean_text(v, [])) for k, v in form.items() if k in FIELD_KEYS and v}
    form = {k: v[:500] for k, v in form.items() if v}
    required = [x for x in (await db.get_setting("required_fields")).split(",") if x]
    if problems := form_problems(form, required):
        return False, "Не заполнено: " + ", ".join(problems), None

    req_id = await db.create_request(
        source_chat_id=source_chat_id, source_message_id=0, manager_id=user_id,
        client_name=form.get("name"), phone=form.get("phone"), tag=t["display"], partner_chat_id=t["chat_id"],
        car=form.get("car"), issue_date=form.get("issue_date"), comment=form.get("comment"),
    )
    body = render_form(form)
    try:
        pmid = await bot.send_message(
            t["chat_id"], truncate(f"📋 Заявка №{req_id}\n\n{body}", 4096),
            reply_markup=status_kb(req_id, "new") if await db.get_setting("status_buttons") == "1" else None,
        )
    except TelegramAPIError as e:
        log.warning("Не удалось отправить заявку %s: %s", req_id, e)
        await db.set_status(req_id, "failed", None)
        return False, "Не удалось отправить партнёру. Сообщите администратору.", None
    await db.set_partner_message(req_id, pmid.message_id)
    # копия в чат менеджеров: команда видит заявку, на неё приходят уведомления о статусах
    note = await bot.send_message(
        source_chat_id, truncate(f"✅ Заявка №{req_id} отправлена в #{t['display']}\n\n{body}\n\nОформил(а): {user_name}", 4096))
    await db.set_source_message(req_id, note.message_id)
    return True, f"Заявка №{req_id} отправлена в #{t['display']}", req_id


async def _reject(bot: Bot, chat_id: int, message_id: int, problems: list[str]) -> None:
    key = (chat_id, message_id)
    text = ("❌ Заявка не отправлена. Не заполнено: " + ", ".join(problems) + ".\n\n"
            "💡 Писать заново не нужно. Нажмите на своё сообщение, выберите «Изменить» и допишите. "
            "Бот отправит заявку сам, а это сообщение исчезнет.\n\n"
            f"Шаблон:\n{FORM_TEMPLATE}\n#ТЕГ")
    if old := _errors.get(key):
        try:
            await bot.edit_message_text(text, chat_id=chat_id, message_id=old)
            return
        except TelegramAPIError as e:
            if "not modified" in str(e):
                return
    sent = await bot.send_message(chat_id, text, reply_parameters=ReplyParameters(
        message_id=message_id, allow_sending_without_reply=True))
    _errors[key] = sent.message_id


async def deliver(bot: Bot, msgs: list[Message], chat_id: int, req_id: int, cleaned: str, with_buttons: bool) -> int:
    """Отправляет копию от имени бота: без автора, без ссылки на исходник. Возвращает id сообщения с кнопками."""
    header = f"📋 Заявка №{req_id}"
    body = f"{header}\n\n{cleaned}" if cleaned else header
    kb = status_kb(req_id, "new") if with_buttons else None

    if len(msgs) == 1:
        m = msgs[0]
        if m.text is not None:
            sent = await bot.send_message(chat_id, truncate(body, 4096), reply_markup=kb)
        else:  # фото / документ / видео с подписью — копия с очищенной подписью
            sent = await bot.copy_message(
                chat_id, m.chat.id, m.message_id, caption=truncate(body, 1024), reply_markup=kb
            )
        return sent.message_id

    media = []
    for i, m in enumerate(msgs):
        cap = truncate(body, 1024) if i == 0 else None
        if m.photo:
            media.append(InputMediaPhoto(media=m.photo[-1].file_id, caption=cap))
        elif m.video:
            media.append(InputMediaVideo(media=m.video.file_id, caption=cap))
        elif m.document:
            media.append(InputMediaDocument(media=m.document.file_id, caption=cap))
        elif m.audio:
            media.append(InputMediaAudio(media=m.audio.file_id, caption=cap))
    sent = await bot.send_media_group(chat_id, media)
    if kb is None:
        return sent[0].message_id
    btn = await bot.send_message(  # к альбому кнопки не крепятся — отдельное сообщение в ответ
        chat_id, header, reply_markup=kb,
        reply_parameters=ReplyParameters(message_id=sent[0].message_id, allow_sending_without_reply=True),
    )
    return btn.message_id
