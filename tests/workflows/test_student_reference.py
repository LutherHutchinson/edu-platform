"""Справочник (WORK-M1A-018, WORK-M1A-023): статьи видны всем зачисленным без расписания."""

import re
from urllib.parse import quote, urlencode
from uuid import uuid4

import pytest
from course_support import enroll, make_invite, make_offering, make_student, make_teacher
from knowledge_support import new_article
from people import actor, make_user
from web import get, signed_in

from modules.courses import commands as courses

pytestmark = pytest.mark.django_db

LIST = "/reference"


@pytest.fixture
def student():
    offering = make_offering()
    return enroll(offering, make_teacher(offering))


def test_an_enrolled_student_reads_the_reference_without_a_schedule(student):
    item = new_article(markdown="# GROUP BY\n\nГруппирует строки.")

    index = get(signed_in(student), LIST).content.decode()
    page = get(signed_in(student), f"{LIST}/{item.uuid}").content.decode()

    assert f'href="{LIST}/{item.uuid}"' in index
    assert "GROUP BY" in index and "Группирует строки." in index
    assert page.count("<h1>") == 1
    assert "<h1>GROUP BY</h1>" in page
    assert "Группирует строки." in page
    assert f'href="{LIST}"' in page


def test_articles_are_listed_by_title(student):
    new_article(markdown="# Яблоко")
    new_article(markdown="# Агрегат")

    html = get(signed_in(student), LIST).content.decode()

    assert html.index("Агрегат") < html.index("Яблоко")


def test_an_empty_reference_says_so(student):
    assert "Статей пока нет" in get(signed_in(student), LIST).content.decode()


def test_an_unknown_article_is_not_found(student):
    assert get(signed_in(student), f"{LIST}/{uuid4()}").status_code == 404


def test_without_enrollment_there_is_no_reference():
    item = new_article(markdown="# GROUP BY")
    offering = make_offering()
    pending = make_student()
    courses.request_join(pending, make_invite(offering, make_teacher(offering)).code)

    for who in (actor(user=make_user().uuid), pending):
        assert get(signed_in(who), LIST).status_code == 404
        assert get(signed_in(who), f"{LIST}/{item.uuid}").status_code == 404


def test_staff_are_denied_and_a_guest_goes_to_sign_in():
    offering = make_offering()

    assert get(signed_in(make_teacher(offering)), LIST).status_code == 403
    assert get(signed_in(), LIST)["Location"] == "/login"


def test_the_menu_leads_to_the_reference(student):
    assert f'href="{LIST}"' in get(signed_in(student), "/login").content.decode()


def article(title, subject=None, topic=None, body="Пояснение."):
    return new_article(markdown=f"# {title}\n\n{body}", subject=subject, topic=topic)


def shown(student, **params):
    query = f"?{urlencode(params)}" if params else ""
    return get(signed_in(student), f"{LIST}{query}").content.decode()


def cards(html):
    return re.findall(r"<h3>(.*?)</h3>", html)


def menu(html, label):
    """Пункты переключателя: (название, выбран ли)."""
    nav = re.search(rf'<nav[^>]*aria-label="{label}"[^>]*>(.*?)</nav>', html, re.S).group(1)
    found = re.findall(r"<a ([^>]*)>(.*?)</a>", nav, re.S)
    return [(" ".join(re.sub(r"<.*?>", " ", text).split()), "aria-current" in attrs) for attrs, text in found]


def test_subjects_with_articles_become_a_switch_and_nameless_go_last(student):
    article("Без места")
    article("print", "Python", "Вывод")
    article("SELECT", "SQL", "Основы")
    article("input", "Python", "Ввод")

    html = shown(student)

    assert menu(html, "Предметы") == [("Python", True), ("SQL", False), ("Прочее", False)]
    assert sorted(cards(html)) == ["input", "print"]
    assert cards(shown(student, subject="SQL")) == ["SELECT"]
    assert cards(shown(student, subject="")) == ["Без места"]


def test_topics_of_the_subject_are_counted_and_filter_the_cards(student):
    article("SUM", "SQL", "Агрегация")
    article("AVG", "SQL", "Агрегация")
    article("SELECT", "SQL", "Основы")
    article("прочее", "SQL")
    article("print", "Python", "Вывод")

    everything = shown(student, subject="SQL")
    one = shown(student, subject="SQL", topic="Агрегация")

    assert menu(everything, "Темы") == [
        ("Все темы 4", True),
        ("Агрегация 2", False),
        ("Основы 1", False),
        ("Без темы 1", False),
    ]
    assert cards(everything) == ["AVG", "SUM", "SELECT", "прочее"]
    assert menu(one, "Темы")[1] == ("Агрегация 2", True)
    assert cards(one) == ["AVG", "SUM"]
    assert cards(shown(student, subject="SQL", topic="")) == ["прочее"]


def test_an_unknown_subject_or_topic_shows_what_there_is(student):
    article("SELECT", "SQL", "Основы")

    assert cards(shown(student, subject="Cobol")) == ["SELECT"]
    assert cards(shown(student, subject="SQL", topic="Нет такой")) == ["SELECT"]


def test_a_card_shows_the_example_and_leads_to_neighbours(student):
    body = "Складывает значения.\n\n```sql\nSELECT SUM(x) FROM t;\n```\n\nДальше только в статье."
    total = article("SUM", "SQL", "Агрегация", body)
    average = article("AVG", "SQL", "Агрегация")
    article("SELECT", "SQL", "Основы")

    html = shown(student, subject="SQL", topic="Агрегация")
    card = next(part for part in html.split("<article")[1:] if "<h3>SUM</h3>" in part)

    assert "Складывает значения." in card and '<span class="k">SELECT</span>' in card
    assert "Дальше только в статье" not in html
    assert f'href="{LIST}/{total.uuid}"' in card
    assert "См. также" in card and f'href="{LIST}/{average.uuid}"' in card
    assert "SELECT</a>" not in card


def test_subject_and_topic_names_are_shown_as_text(student):
    article("X", "<b>S</b>", '"><img src=x>')

    html = shown(student)

    assert "<b>S</b>" not in html and "<img src=x>" not in html
    assert "&lt;b&gt;S&lt;/b&gt;" in html


def test_search_looks_in_titles_and_texts_of_every_subject(student):
    article("Сортировка списка", "Python", "Коллекции")
    article("ORDER BY", "SQL", "Выборка", "Это СОРТИРОВКА результата.")
    article("ls", "Терминал", "Файлы")

    html = shown(student, q="  сортиров ", subject="Терминал")

    assert sorted(cards(html)) == ["ORDER BY", "Сортировка списка"]
    assert "Python · Коллекции" in html and "SQL · Выборка" in html
    assert 'aria-label="Темы"' not in html
    assert 'value="сортиров"' in html


def test_search_sees_text_that_the_card_does_not_show(student):
    article("A", "SQL", "Т", "Первый абзац.\n\nРедкое слово дальше.")
    article("B", "SQL", "Т")

    assert cards(shown(student, q="редкое")) == ["A"]


def test_search_that_finds_nothing_says_so_and_can_be_reset(student):
    article("SELECT", "SQL", "Основы")

    html = shown(student, q="такого нет")

    assert "Ничего не нашлось" in html and cards(html) == []
    assert f'href="{LIST}"' in html


def test_an_empty_search_shows_the_usual_page(student):
    article("SELECT", "SQL", "Основы")

    assert menu(shown(student, q="   "), "Темы")[0] == ("Все темы 1", True)


def test_the_search_query_is_shown_as_text_and_cut(student):
    article("SELECT", "SQL", "Основы")

    html = shown(student, q='"><img src=x>' + "я" * 500)

    assert "<img src=x>" not in html
    assert "я" * 101 not in html


def test_search_needs_an_enrollment():
    assert get(signed_in(actor(user=make_user().uuid)), f"{LIST}?q=a").status_code == 404


def test_the_reference_offers_to_copy_examples(student):
    article("SELECT", "SQL", "Основы", "```sql\nSELECT 1;\n```")

    html = shown(student)

    assert "data-copy" in html
    assert '<script src="/static/js/copy.js" defer></script>' in html


def opened(student, item):
    return get(signed_in(student), f"{LIST}/{item.uuid}").content.decode()


def test_an_article_shows_its_place_and_neighbours_of_the_topic(student):
    total = article("SUM", "SQL", "Агрегация данных")
    average = article("AVG", "SQL", "Агрегация данных")
    other = article("SELECT", "SQL", "Основы")
    elsewhere = article("len", "Python", "Агрегация данных")

    html = opened(student, total)

    subject = urlencode({"subject": "SQL"})
    topic = urlencode({"subject": "SQL", "topic": "Агрегация данных"}, quote_via=quote).replace("&", "&amp;")
    assert f'href="{LIST}?{subject}"' in html and f'href="{LIST}?{topic}"' in html
    assert "Ещё по теме" in html and f'href="{LIST}/{average.uuid}"' in html
    for hidden in (total, other, elsewhere):
        assert f'href="{LIST}/{hidden.uuid}"' not in html


def test_a_lonely_article_has_no_neighbours_block(student):
    html = opened(student, article("SELECT"))

    assert "Прочее" in html and "Без темы" in html
    assert "Ещё по теме" not in html


def test_examples_of_an_article_can_be_copied(student):
    html = opened(student, article("SELECT", "SQL", "Основы", "```sql\nSELECT 1;\n```"))

    assert re.search(r'<article class="panel lesson" data-copy>', html)
    assert '<script src="/static/js/copy.js" defer></script>' in html


def test_names_on_the_article_page_are_shown_as_text(student):
    html = opened(student, article("X", "<b>S</b>", '"><img src=x>'))

    assert "<b>S</b>" not in html and "<img src=x>" not in html
