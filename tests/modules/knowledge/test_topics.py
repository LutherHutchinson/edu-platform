from uuid import uuid4

import pytest
from course_support import ADMIN
from django.db import connection
from html_support import violations
from knowledge_support import content, new_article
from people import actor, guest, make_user

from modules.audit.models import AuditEvent
from modules.knowledge import queries
from modules.knowledge.exceptions import Forbidden, ValidationError
from modules.knowledge.models import ReferenceArticle

pytestmark = pytest.mark.django_db

TEXT = "# GROUP BY\n\nГруппирует **строки**.\n\n```sql\nSELECT 1;\n```\n\nПодробности дальше."


def reader():
    return actor(user=make_user().uuid)


def cards():
    return queries.article_cards(reader())


def stored():
    row = ReferenceArticle.objects.get()
    return row.subject, row.topic


def test_subject_and_topic_are_stored_and_trimmed():
    ref = new_article(content(), "group-by", TEXT, subject="  SQL ", topic="Агрегация   и группировка")

    assert stored() == ("SQL", "Агрегация и группировка")
    event = AuditEvent.objects.get(object_uuid=ref.uuid)
    assert (event.data["subject"], event.data["topic"]) == ("SQL", "Агрегация и группировка")


def test_reload_without_them_keeps_subject_and_topic():
    who = content()
    new_article(who, "group-by", TEXT, subject="SQL", topic="Агрегация")

    new_article(who, "group-by", "# GROUP BY")

    assert stored() == ("SQL", "Агрегация")


def test_reload_moves_the_article_to_another_topic():
    who = content()
    new_article(who, "group-by", TEXT, subject="SQL", topic="Основы")

    new_article(who, "group-by", TEXT, subject="SQL", topic="Агрегация")

    assert stored() == ("SQL", "Агрегация")


def test_application_role_may_move_the_article():
    who = content()
    new_article(who, "group-by", TEXT, subject="SQL", topic="Основы")
    with connection.cursor() as cur:
        cur.execute("SET LOCAL ROLE edu_app")

    new_article(who, "group-by", TEXT, subject="Python", topic="Строки")

    assert stored() == ("Python", "Строки")


@pytest.mark.parametrize("field", ["subject", "topic"])
@pytest.mark.parametrize("bad", ["я" * 64, "a\x00b", "a\ud800b", 5])
def test_bad_subject_or_topic_is_refused(field, bad):
    with pytest.raises(ValidationError):
        new_article(content(), "group-by", TEXT, **{field: bad})

    assert not ReferenceArticle.objects.exists()


def test_other_roles_cannot_load_an_article_with_a_topic():
    with pytest.raises(Forbidden):
        new_article(ADMIN, "group-by", TEXT, subject="SQL", topic="Агрегация")

    assert not ReferenceArticle.objects.exists()


def test_card_has_the_first_paragraph_and_the_first_code_block():
    ref = new_article(content(), "group-by", TEXT, subject="SQL", topic="Агрегация")

    (card,) = cards()

    assert (card.uuid, card.title, card.subject, card.topic) == (ref.uuid, "GROUP BY", "SQL", "Агрегация")
    assert card.summary_html == "<p>Группирует <strong>строки</strong>.</p>\n"
    assert card.example_html.startswith('<pre><code class="language-sql">')
    assert '<span class="k">SELECT</span>' in card.example_html
    assert "Подробности" not in card.summary_html + card.example_html


def test_card_of_a_bare_article_has_only_the_title():
    new_article(content(), uuid4().hex[:8], "# Только название\n\n- пункт списка")

    (card,) = cards()

    assert (card.title, card.summary_html, card.example_html) == ("Только название", "", "")


def test_card_never_passes_markup_through():
    new_article(content(), "x", "# X\n\n<img src=x onerror=alert(1)>\n\n```\n<script>alert(1)</script>\n```")

    (card,) = cards()

    assert violations(card.summary_html + card.example_html) == []
    assert "<script" not in card.example_html and "<img" not in card.summary_html


def test_cards_show_only_the_current_version_in_title_order():
    who = content()
    new_article(who, "b", "# Яблоко")
    new_article(who, "a", "# старое")
    new_article(who, "a", "# арбуз")

    assert [card.title for card in cards()] == ["арбуз", "Яблоко"]


def test_guest_gets_no_cards():
    with pytest.raises(Forbidden):
        queries.article_cards(guest())


@pytest.mark.parametrize("query", ["группирует строки вместе", "select distinct", "group by"])
def test_search_ignores_line_breaks_and_code_marks(query):
    article = new_article(content(), markdown="# `SELECT` DISTINCT\n\nГруппирует **строки**\nвместе: `GROUP` `BY`.")

    assert queries.search_articles(reader(), query) == {article.uuid}
