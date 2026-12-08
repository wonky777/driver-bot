"""Разбор текста заявки: хештеги, очистка от следов менеджера, ФИО и телефон."""
import re

TAG_RE = re.compile(r"(?<![\w#])#(\w{1,64})")
TAG_NAME_RE = re.compile(r"^#?(\w{1,40})$")
MENTION_RE = re.compile(r"(?<![\w.@])@[A-Za-z][A-Za-z0-9_]{3,31}\b")
LINK_RE = re.compile(
    r"(?:https?://)?(?:www\.)?(?:t\.me|telegram\.me|telegram\.dog)/\S+|tg://\S+", re.I
)
NAME_LABEL_RE = re.compile(
    r"^\s*(?:ФИО|Ф\.И\.О\.?|Имя|Клиент|Водитель|Кандидат)\s*[:\-–—]\s*(.+?)\s*$", re.I | re.M
)
PHONE_LABEL_RE = re.compile(r"^\s*(?:Телефон|Тел\.?|Номер|Phone)\s*[:\-–—]\s*(.+?)\s*$", re.I | re.M)
PHONE_RE = re.compile(r"(?<!\d)\+?\d[\d\s\-()]{8,}\d(?!\d)")


def norm_tag(tag: str) -> str:
    """Регистр и ё/е не влияют на распределение."""
    return tag.lstrip("#").casefold().replace("ё", "е")


def valid_tag_name(raw: str) -> str | None:
    m = TAG_NAME_RE.match(raw.strip())
    return m.group(1) if m else None


def extract_tags(text: str) -> list[str]:
    seen: list[str] = []
    for m in TAG_RE.finditer(text or ""):
        t = norm_tag(m.group(1))
        if t not in seen:
            seen.append(t)
    return seen


def clean_text(text: str, remove_tags: list[str]) -> str:
    """Убирает служебные хештеги, @упоминания и ссылки на Telegram-аккаунты/чаты."""
    rm = {norm_tag(t) for t in remove_tags}
    text = TAG_RE.sub(lambda m: "" if norm_tag(m.group(1)) in rm else m.group(0), text or "")
    text = LINK_RE.sub("", text)
    text = MENTION_RE.sub("", text)
    out: list[str] = []
    for line in text.splitlines():
        line = re.sub(r"[ \t]{2,}", " ", line).rstrip()
        if not line.strip():
            if out and out[-1] == "":
                continue
            out.append("")
        else:
            out.append(line)
    return "\n".join(out).strip()


def extract_fields(text: str) -> tuple[str | None, str | None]:
    name = phone = None
    if m := NAME_LABEL_RE.search(text):
        name = m.group(1)
    if m := PHONE_LABEL_RE.search(text):
        phone = m.group(1)
    elif m := PHONE_RE.search(text):
        phone = m.group(0).strip()
    if not name:  # формат без подписей: «Иван Иванов» первой строкой
        for line in text.splitlines():
            s = line.strip()
            if not s or ":" in s or s.startswith("#") or len(s) > 60:
                continue
            if sum(c.isdigit() for c in s) > 2:
                continue
            name = s
            break
    return (name[:200] if name else None, phone[:50] if phone else None)


def truncate(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"
