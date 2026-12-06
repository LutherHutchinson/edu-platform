from uuid import uuid4

import pytest
from course_support import ADMIN, make_offering, make_student, make_teacher
from knowledge_support import content, digest, new_article, new_lecture
from people import actor, guest

from modules.audit import queries as audit
from modules.audit.contracts import ObjectRef
from modules.knowledge import commands
from modules.knowledge.exceptions import Forbidden, ValidationError
from modules.knowledge.models import Lecture, LectureVersion, ReferenceArticle, ReferenceArticleVersion

pytestmark = pytest.mark.django_db


def events(kind, ref):
    return [e for e in audit.events_for(ADMIN, ObjectRef(kind, ref.uuid))]


# F-KNW-01
def test_content_loads_first_lecture_version():
    who, course = content(), uuid4()

    ref = new_lecture(who, course, "intro", "# Введение\n\nТекст")

    assert (ref.course_uuid, ref.slug, ref.number, ref.checksum) == (course, "intro", 1, digest("# Введение\n\nТекст"))
    lecture = Lecture.objects.get()
    assert (lecture.uuid, lecture.current_version) == (ref.uuid, 1)
    assert LectureVersion.objects.get().markdown == "# Введение\n\nТекст"
    found = events("lecture", ref)
    assert [e.action for e in found] == ["material.version_loaded"]
    assert "Введение" not in repr(found)


def test_content_loads_first_article_version():
    ref = new_article(content(), "glossary", "# Термины")

    assert (ref.slug, ref.number) == ("glossary", 1)
    assert ReferenceArticle.objects.get().current_version == 1
    assert [e.action for e in events("article", ref)] == ["material.version_loaded"]


# F-KNW-02
def test_new_version_keeps_the_old_one():
    who, course = content(), uuid4()
    first = new_lecture(who, course, "intro", "один")

    second = new_lecture(who, course, "intro", "два")

    assert (second.uuid, second.number) == (first.uuid, 2)
    assert Lecture.objects.get().current_version == 2
    assert list(LectureVersion.objects.order_by("number").values_list("number", "markdown")) == [
        (1, "один"),
        (2, "два"),
    ]


def test_same_text_still_makes_a_new_version_and_articles_follow_the_rule():
    who = content()

    assert new_article(who, "a", "текст").number == 1
    assert new_article(who, "a", "текст").number == 2
    assert ReferenceArticleVersion.objects.count() == 2


def test_same_slug_in_different_courses_are_different_lectures():
    who = content()

    one, two = new_lecture(who, uuid4(), "intro"), new_lecture(who, uuid4(), "intro")

    assert one.uuid != two.uuid
    assert Lecture.objects.count() == 2


# F-KNW-03
@pytest.mark.parametrize(
    "who",
    [
        lambda: actor("admin"),
        lambda: make_teacher(make_offering()),
        make_student,
        lambda: content(mfa=False),
        guest,
    ],
)
def test_other_roles_cannot_load(who):
    with pytest.raises(Forbidden):
        new_lecture(who())
    with pytest.raises(Forbidden):
        new_article(who())

    assert not Lecture.objects.exists()
    assert not ReferenceArticle.objects.exists()


def test_unauthorized_caller_gets_forbidden_before_input_checks():
    for who in (make_student(), content(mfa=False), guest()):
        with pytest.raises(Forbidden):
            commands.load_lecture(who, "x", "Bad Slug", "", ["f"], "nope")
        with pytest.raises(Forbidden):
            commands.load_article(who, "Bad Slug", "", "nope")


# F-KNW-04
@pytest.mark.parametrize(
    "kw",
    [
        {"markdown": "", "checksum": digest("")},
        {"markdown": "   \n ", "checksum": digest("   \n ")},
        {"markdown": None, "checksum": "0" * 64},
        {"markdown": b"abc", "checksum": "0" * 64},
        {"markdown": "a\x00b", "checksum": digest("a\x00b")},
        {"markdown": "a\ud800b", "checksum": "0" * 64},
        {"markdown": "я" * 200_001, "checksum": digest("я" * 200_001)},
        {"markdown": "текст", "checksum": digest("другой текст")},
        {"markdown": "текст", "checksum": digest("текст").upper()},
        {"markdown": "текст", "checksum": digest("текст")[:-1]},
        {"markdown": "текст", "checksum": None},
        {"markdown": "текст", "checksum": 123},
        {"markdown": "текст", "attachments": ["file"]},
        {"markdown": "текст", "attachments": None},
        {"markdown": "текст", "slug": ""},
        {"markdown": "текст", "slug": "Intro"},
        {"markdown": "текст", "slug": "a_b"},
        {"markdown": "текст", "slug": "-a"},
        {"markdown": "текст", "slug": "a" * 64},
        {"markdown": "текст", "slug": None},
        {"markdown": "текст", "course": "x"},
        {"markdown": "текст", "course": None},
    ],
)
def test_invalid_lecture_input_is_refused(kw):
    who = content()
    seed = new_lecture(who, uuid4(), "seed", "исходный")
    args = {"course": uuid4(), "slug": "intro", "attachments": []} | kw
    if "checksum" not in args:
        args["checksum"] = digest(args["markdown"])

    with pytest.raises(ValidationError):
        commands.load_lecture(
            who, args["course"], args["slug"], args["markdown"], args["attachments"], args["checksum"]
        )

    assert Lecture.objects.get().uuid == seed.uuid
    assert LectureVersion.objects.count() == 1


def test_failed_load_keeps_the_current_version():
    who, course = content(), uuid4()
    new_lecture(who, course, "intro", "рабочий")

    with pytest.raises(ValidationError):
        commands.load_lecture(who, course, "intro", "битый", [], digest("другое"))

    assert Lecture.objects.get().current_version == 1
    assert LectureVersion.objects.count() == 1


@pytest.mark.parametrize("bad", [{"slug": "A"}, {"markdown": "", "checksum": digest("")}, {"checksum": "x"}])
def test_invalid_article_input_is_refused(bad):
    args = {"slug": "glossary", "markdown": "текст", "checksum": digest("текст")} | bad

    with pytest.raises(ValidationError):
        commands.load_article(content(), args["slug"], args["markdown"], args["checksum"])

    assert not ReferenceArticle.objects.exists()


# F-KNW-05
def test_limit_text_and_emoji_are_accepted():
    who = content()
    text = "я" * 200_000

    assert new_lecture(who, uuid4(), "big", text).number == 1
    assert new_article(who, "emoji", "Привет 👋 мир").checksum == digest("Привет 👋 мир")
    assert new_lecture(who, uuid4(), "a" * 63).slug == "a" * 63


# F-KNW-08
def test_failed_audit_leaves_no_version(monkeypatch):
    def boom(*_a, **_k):
        raise RuntimeError("audit down")

    monkeypatch.setattr(commands.audit, "record", boom)
    with pytest.raises(RuntimeError):
        new_lecture(content())
    with pytest.raises(RuntimeError):
        new_article(content())

    assert not Lecture.objects.exists()
    assert not ReferenceArticle.objects.exists()
