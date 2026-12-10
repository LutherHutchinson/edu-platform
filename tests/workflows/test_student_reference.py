"""Справочник (WORK-M1A-018, срез 3): статьи видны всем зачисленным без расписания."""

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
    assert "GROUP BY" in index and "Группирует" not in index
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
