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


def strip_tags(text: str, remove_tags: list[str]) -> str:
    """Убирает только служебные хештеги, остальное не трогает."""
    rm = {norm_tag(t) for t in remove_tags}
    return TAG_RE.sub(lambda m: "" if norm_tag(m.group(1)) in rm else m.group(0), text or "")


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


# ---------------- единая форма заявки ----------------
FORM_FIELDS: list[tuple[str, str, tuple[str, ...]]] = [
    ("name", "ФИО", ("фио", "ф.и.о", "ф.и.о.", "имя", "клиент", "водитель", "кандидат")),
    ("phone", "Телефон", ("телефон", "тел", "тел.", "номер", "phone")),
    ("car", "Автомобиль", ("автомобиль", "авто", "машина", "модель")),
    ("issue_date", "Дата выдачи", ("дата выдачи", "дата", "выдача")),
    ("comment", "Комментарий", ("комментарий", "коммент", "примечание", "комм")),
]
FIELD_TITLES = {k: t for k, t, _ in FORM_FIELDS}
FIELD_KEYS = set(FIELD_TITLES)
_ALIASES = {a: k for k, _, al in FORM_FIELDS for a in al}
_LABEL_RE = re.compile(r"^\s*([^\W\d][\w. ]{0,20}?)\s*[:\-–—]\s*(.*)$")

FORM_TEMPLATE = "\n".join(f"{t}: " for _, t, _ in FORM_FIELDS)


def parse_form(text: str) -> dict[str, str]:
    """Поля «Подпись: значение». Строки без подписи дописываются к предыдущему полю."""
    form: dict[str, str] = {}
    last = None
    for line in (text or "").splitlines():
        m = _LABEL_RE.match(line)
        key = _ALIASES.get(m.group(1).strip().casefold().replace("ё", "е")) if m else None
        if key:
            form[key] = m.group(2).strip()
            last = key
        elif last and line.strip():
            form[last] = (form[last] + "\n" + line.strip()).strip()
    return {k: v for k, v in form.items() if v}


def phone_ok(phone: str | None) -> bool:
    return bool(phone) and sum(c.isdigit() for c in phone) >= 10


def form_problems(form: dict[str, str], required: list[str]) -> list[str]:
    problems = [FIELD_TITLES[k] for k in required if not form.get(k)]
    if form.get("phone") and not phone_ok(form["phone"]):
        problems.append("Телефон (нужно 10 или 11 цифр)")
    return problems


FIELD_ICONS = {"name": "👤", "phone": "📞", "car": "🚗", "issue_date": "📅 Дата выдачи:", "comment": "💬"}


def render_form(form: dict[str, str]) -> str:
    """Вид заявки у партнёра: по строке на поле, с иконками."""
    return "\n".join(f"{FIELD_ICONS[k]} {form[k]}" for k, _, _ in FORM_FIELDS if form.get(k))
