"""Публикация из интерфейса (WORK-M1A-027, срез 1): ожидаемая версия, списки, исходник, предпросмотр."""

from uuid import uuid4

import pytest
from course_support import ADMIN, make_student
from html_support import violations
from knowledge_support import content, digest, new_article, new_lecture
from people import actor, guest

from modules.knowledge import commands, queries
from modules.knowledge.exceptions import Forbidden, NotFound, ValidationError, VersionConflict
from modules.knowledge.models import Lecture, LectureVersion, ReferenceArticle, ReferenceArticleVersion

pytestmark = pytest.mark.django_db

OUTSIDERS = [make_student, lambda: actor("teacher"), lambda: ADMIN, lambda: content(mfa=False), guest]


def lecture(course, text, expected, slug="intro"):
    return commands.load_lecture(content(), course, slug, text, [], digest(text), expected_number=expected)


def article(text, expected, slug="joins"):
    return commands.load_article(content(), slug, text, digest(text), expected_number=expected)


def test_a_matching_expected_number_publishes_the_next_version():
    course = uuid4()

    assert lecture(course, "один", 0).number == 1
    assert lecture(course, "два", 1).number == 2
    assert article("один", 0).number == 1
    assert article("два", 1).number == 2


@pytest.mark.parametrize("expected", [0, 2])
def test_a_stale_expected_number_changes_nothing(expected):
    course = uuid4()
    lecture(course, "один", 0)
    article("один", 0)

    with pytest.raises(VersionConflict):
        lecture(course, "два", expected)
    with pytest.raises(VersionConflict):
        article("два", expected)

    assert LectureVersion.objects.count() == ReferenceArticleVersion.objects.count() == 1


def test_an_expected_version_of_a_missing_material_creates_no_row():
    with pytest.raises(VersionConflict):
        lecture(uuid4(), "текст", 1)
    with pytest.raises(VersionConflict):
        article("текст", 1)

    assert not Lecture.objects.exists() and not ReferenceArticle.objects.exists()


@pytest.mark.parametrize("expected", [-1, "1", True])
def test_expected_number_is_a_non_negative_integer(expected):
    with pytest.raises(ValidationError):
        lecture(uuid4(), "текст", expected)


def test_lists_show_the_current_version_of_each_material():
    course = uuid4()
    item = new_lecture(course=course, slug="b-second", markdown="# Яблоко")
    new_lecture(course=course, slug="b-second", markdown="# Яблоко два")
    new_lecture(course=course, slug="a-first", markdown="без заголовка")
    new_lecture(markdown="# Чужой курс")
    new_article(slug="joins", markdown="# Соединения")

    rows = queries.list_lectures(content(), course)

    assert [(r.slug, r.title, r.number) for r in rows] == [("a-first", "a-first", 1), ("b-second", "Яблоко два", 2)]
    assert rows[1].uuid == item.uuid
    assert [(r.slug, r.title) for r in queries.list_articles(content())] == [("joins", "Соединения")]


def test_source_is_the_markdown_of_the_current_version():
    course = uuid4()
    item = new_lecture(course=course, slug="intro", markdown="# Один")
    new_lecture(course=course, slug="intro", markdown="# Два")
    page = new_article(slug="joins", markdown="# Соединения", subject="SQL", topic="JOIN")

    found = queries.lecture_source(content(), item.uuid)
    other = queries.article_source(content(), page.uuid)

    assert (found.course_uuid, found.slug, found.number, found.markdown) == (course, "intro", 2, "# Два")
    assert (other.slug, other.markdown, other.subject, other.topic) == ("joins", "# Соединения", "SQL", "JOIN")


def test_an_unknown_source_is_not_found():
    with pytest.raises(NotFound):
        queries.lecture_source(content(), uuid4())
    with pytest.raises(NotFound):
        queries.article_source(content(), uuid4())


@pytest.mark.parametrize("who", OUTSIDERS)
def test_only_content_reads_sources_lists_and_previews(who):
    item = new_lecture()
    page = new_article()

    for call in (
        lambda u: queries.list_lectures(u, uuid4()),
        queries.list_articles,
        lambda u: queries.lecture_source(u, item.uuid),
        lambda u: queries.article_source(u, page.uuid),
        lambda u: queries.preview(u, "# Текст"),
    ):
        with pytest.raises(Forbidden):
            call(who())


def test_preview_renders_safely_and_saves_nothing():
    title, html = queries.preview(content(), "# Тема\n\n<script>alert(1)</script>\n\n[x](javascript:alert(1))")

    assert title == "Тема"
    assert violations(html) == []
    assert not Lecture.objects.exists()


@pytest.mark.parametrize("text", ["", "   ", "x" * 200_001, "a\x00b", None])
def test_preview_has_the_same_text_limits_as_publication(text):
    with pytest.raises(ValidationError):
        queries.preview(content(), text)
