"""Страницы «Материалы» (WORK-M1A-027, срез 1)."""

import re

import pytest
from assignment_support import content, make_course
from course_support import ADMIN, enroll, interval, make_offering, make_teacher
from knowledge_support import new_article, new_lecture
from people import actor, make_user
from web import get, post, signed_in

from modules.courses import commands as courses
from modules.courses.contracts import Target
from modules.knowledge.models import Lecture, LectureVersion, ReferenceArticle, ReferenceArticleVersion

pytestmark = pytest.mark.django_db


@pytest.fixture
def course():
    return make_course()


@pytest.fixture
def author():
    return signed_in(content())


def new_url(course):
    return f"/materials/courses/{course.uuid}/lectures/new"


def form(**kw):
    return {"slug": "intro", "markdown": "# Введение\n\nТекст.", "expected_number": "0", "action": "publish"} | kw


def test_a_published_lecture_reaches_the_group_it_was_opened_to(author, course):
    offering = make_offering(course=course)
    teacher = make_teacher(offering)
    student = enroll(offering, teacher)

    done = post(author, new_url(course), form())
    item = Lecture.objects.get()
    courses.set_availability(
        teacher, offering.uuid, offering.group_uuids[0], Target("lecture", item.uuid), *interval(start=-1), None
    )

    assert done.status_code == 302 and done["Location"].startswith(f"/materials/lectures/{item.uuid}")
    page = get(signed_in(student), f"/my/courses/{offering.uuid}/lectures/{item.uuid}").content.decode()
    assert "<h1>Введение</h1>" in page and "Текст." in page


def test_the_lists_lead_to_every_material(author, course):
    lecture = new_lecture(course=course.uuid, markdown="# Выборка")
    article = new_article(markdown="# Соединения")

    home = get(author, "/materials").content.decode()
    inside = get(author, f"/materials/courses/{course.uuid}").content.decode()
    articles = get(author, "/materials/articles").content.decode()

    assert f'href="/materials/courses/{course.uuid}"' in home and 'href="/materials/articles"' in home
    assert "Выборка" in inside and f'href="/materials/lectures/{lecture.uuid}"' in inside
    assert f'href="{new_url(course)}"' in inside
    assert "Соединения" in articles and f'href="/materials/articles/{article.uuid}"' in articles


def test_the_edit_page_offers_the_current_text_and_publishes_the_next_version(author, course):
    item = new_lecture(course=course.uuid, slug="intro", markdown="\nПервая </textarea> строка")
    path = f"/materials/lectures/{item.uuid}"

    html = get(author, path).content.decode()
    done = post(author, path, form(markdown="Вторая\r\nверсия", expected_number="1"))

    assert "Первая &lt;/textarea&gt; строка" in html
    assert 'name="expected_number" value="1"' in html
    assert done.status_code == 302
    assert LectureVersion.objects.get(number=2).markdown == "Вторая\nверсия"


def test_an_article_keeps_its_place_and_can_move(author):
    page = new_article(slug="joins", markdown="# Соединения", subject="SQL", topic="JOIN")
    path = f"/materials/articles/{page.uuid}"

    html = get(author, path).content.decode()
    post(author, path, form(expected_number="1", subject="SQL", topic="Соединения"))

    assert 'value="SQL"' in html and 'value="JOIN"' in html
    row = ReferenceArticle.objects.get()
    assert (row.current_version, row.subject, row.topic) == (2, "SQL", "Соединения")


def test_a_new_article_is_published(author):
    done = post(author, "/materials/articles/new", form(slug="joins", subject="", topic=""))

    assert done.status_code == 302
    assert ReferenceArticle.objects.get().slug == "joins"


def test_preview_shows_the_text_without_running_or_saving_it(author, course):
    text = "# Черновик\n\n<script>alert(1)</script>\n\n[x](javascript:alert(1))"

    res = post(author, new_url(course), form(markdown=text, action="preview"))
    html = res.content.decode()

    assert res.status_code == 200
    assert "Предпросмотр" in html and "Черновик" in html
    assert "<script>alert" not in html and 'href="javascript:' not in html
    assert not Lecture.objects.exists()


def test_sending_the_same_form_twice_makes_one_version(author, course):
    first = post(author, new_url(course), form())
    again = post(author, new_url(course), form())

    assert first.status_code == again.status_code == 302
    assert first["Location"] == again["Location"]
    assert LectureVersion.objects.count() == 1


def test_the_second_tab_is_refused_and_keeps_its_text(author, course):
    item = new_lecture(course=course.uuid, slug="intro", markdown="основа")
    path = f"/materials/lectures/{item.uuid}"
    post(author, path, form(markdown="из первой вкладки", expected_number="1"))

    res = post(author, path, form(markdown="из второй вкладки", expected_number="1"))
    html = res.content.decode()

    assert res.status_code == 409
    assert "из второй вкладки" in html and 'name="expected_number" value="1"' in html
    assert LectureVersion.objects.count() == 2


def test_a_new_lecture_does_not_overwrite_an_existing_address(author, course):
    new_lecture(course=course.uuid, slug="intro", markdown="прежняя")

    res = post(author, new_url(course), form())

    assert res.status_code == 409
    assert LectureVersion.objects.count() == 1


@pytest.mark.parametrize(
    "data",
    [{"slug": "Плохой адрес"}, {"markdown": " "}, {"expected_number": ""}, {"expected_number": "x"}],
)
def test_bad_input_is_explained_and_nothing_is_published(author, course, data):
    res = post(author, new_url(course), form(**data))

    assert res.status_code == 422
    assert 'role="alert"' in res.content.decode()
    assert not LectureVersion.objects.exists()


@pytest.mark.parametrize("who", [lambda: actor("teacher"), lambda: ADMIN, lambda: content(mfa=False), None])
def test_only_the_author_opens_and_sends_the_forms(who, course):
    lecture = new_lecture(course=course.uuid)
    article = new_article()
    # учётная запись нужна настоящая: роли веб читает из базы
    client = signed_in(_stored(who())) if who else signed_in()
    refused = 403 if who else 302
    before = (LectureVersion.objects.count(), ReferenceArticleVersion.objects.count())

    for path in (
        "/materials",
        f"/materials/courses/{course.uuid}",
        new_url(course),
        f"/materials/lectures/{lecture.uuid}",
        "/materials/articles",
        "/materials/articles/new",
        f"/materials/articles/{article.uuid}",
    ):
        assert get(client, path).status_code == refused, path
    for path in (new_url(course), f"/materials/lectures/{lecture.uuid}", "/materials/articles/new"):
        for action in ("preview", "publish"):
            assert post(client, path, form(action=action)).status_code == refused, path

    assert (LectureVersion.objects.count(), ReferenceArticleVersion.objects.count()) == before


def _stored(who):
    return actor(*[r.name for r in who.roles], mfa=who.mfa_passed, user=make_user().uuid)


def test_the_menu_offers_materials_to_the_author_only(author):
    assert re.search(r'href="/materials"[^>]*>', get(author, "/materials").content.decode())
    teacher = make_teacher(make_offering())
    assert 'href="/materials"' not in get(signed_in(teacher), "/teaching").content.decode()


def test_a_taken_lecture_address_is_named(author, course):
    post(author, new_url(course), form())

    response = post(author, new_url(course), form(markdown="# Другая"))

    assert response.status_code == 409 and "Адрес уже занят" in response.content.decode()
    assert LectureVersion.objects.count() == 1


def test_a_taken_article_address_is_named(author):
    post(author, "/materials/articles/new", form(subject="", topic=""))

    response = post(author, "/materials/articles/new", form(markdown="# Другая", subject="", topic=""))

    assert response.status_code == 409 and "Адрес уже занят" in response.content.decode()
    assert ReferenceArticleVersion.objects.count() == 1
