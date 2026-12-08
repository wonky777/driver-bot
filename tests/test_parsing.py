from bot.parsing import clean_text, extract_fields, extract_tags, norm_tag, valid_tag_name

TZ_MSG = """ФИО: Иван Иванов
Телефон: +7 999 123-45-67
Автомобиль: TENET T7
Дата выдачи: 15 декабря
Комментарий: готов выйти на работу сразу.

#GRIFON"""


def test_tags_any_place_case_and_cyrillic():
    assert extract_tags("#grifon текст #ГриФон и #Ролим_2") == ["grifon", "грифон", "ролим_2"]
    assert extract_tags("в середине #LevelUp текста") == ["levelup"]
    assert norm_tag("#ЁЛКА") == "елка"
    assert extract_tags("почта a#b и ##x") == []


def test_clean_removes_tag_mentions_links():
    text = "Иван Иванов\nот @manager_max t.me/manager_max\nпочта ivan@mail.ru\n\n\n#GRIFON #другое"
    out = clean_text(text, ["grifon"])
    assert "#GRIFON" not in out and "@manager_max" not in out and "t.me" not in out
    assert "ivan@mail.ru" in out and "#другое" in out
    assert "\n\n\n" not in out


def test_fields_labeled():
    assert extract_fields(clean_text(TZ_MSG, ["grifon"])) == ("Иван Иванов", "+7 999 123-45-67")


def test_fields_unlabeled():
    msg = "Иван Иванов\nТелефон: +7 999 XXX-XX-XX\nАвто: TENET T7\nПриедет завтра в 12:00"
    assert extract_fields(msg) == ("Иван Иванов", "+7 999 XXX-XX-XX")
    assert extract_fields("Петров Пётр\n89991234567") == ("Петров Пётр", "89991234567")


def test_valid_tag_name():
    assert valid_tag_name("#GRIFON") == "GRIFON"
    assert valid_tag_name("Левел_ап") == "Левел_ап"
    assert valid_tag_name("level up") is None
