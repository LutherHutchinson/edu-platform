"""Страница лекции (WORK-M1A-018, срез 2)."""

import re

import pytest
from assignment_support import make_course
from course_support import enroll, interval, make_offering, make_teacher
from knowledge_support import new_lecture
from people import actor, make_user
from web import get, signed_in

from modules.courses import commands as courses
from modules.courses.contracts import Target

pytestmark = pytest.mark.django_db


@pytest.fixture
def stage():
    course = make_course()
    offering = make_offering(2, course=course)
    teacher = make_teacher(offering)
    return course, offering, teacher, enroll(offering, teacher)


def lecture(stage, markdown, group=0, start=-1, course=None):
    own, offering, teacher, _ = stage
    item = new_lecture(course=(course or own).uuid, markdown=markdown)
    window = interval(start=start, hours=48)
    courses.set_availability(
        teacher, offering.uuid, offering.group_uuids[group], Target("lecture", item.uuid), *window, None
    )
    return item


def url(offering, item):
    return f"/my/courses/{offering.uuid}/lectures/{item.uuid}"


def test_an_open_lecture_shows_its_text_under_one_heading(stage):
    _, offering, _, student = stage
    item = lecture(stage, "# Выборка данных\n\nОператор SELECT.\n\n## Условия\n\n```sql\nSELECT 1;\n```")

    res = get(signed_in(student), url(offering, item))
    html = res.content.decode()

    assert res.status_code == 200
    assert html.count("<h1>") == 1
    assert "<h1>Выборка данных</h1>" in html
    assert "<h2>Условия</h2>" in html
    assert "Оператор SELECT." in html
    assert f'href="/my/courses/{offering.uuid}"' in html


def test_raw_html_in_a_lecture_stays_text(stage):
    _, offering, _, student = stage
    item = lecture(stage, "# Лекция\n\n<script>alert(1)</script>")

    html = get(signed_in(student), url(offering, item)).content.decode()

    assert "<script>" not in html
    assert "&lt;script&gt;" in html


def test_the_course_page_links_only_to_open_lectures(stage):
    _, offering, _, student = stage
    ready, later = lecture(stage, "# Первая"), lecture(stage, "# Вторая", start=24)

    html = get(signed_in(student), f"/my/courses/{offering.uuid}").content.decode()

    assert f'href="{url(offering, ready)}"' in html
    assert url(offering, later) not in html


@pytest.mark.parametrize("case", [{"start": 24}, {"group": 1}, {"course": "foreign"}])
def test_a_lecture_out_of_reach_is_not_found(stage, case):
    _, offering, _, student = stage
    if case.get("course"):
        case = {"course": make_course()}
    item = lecture(stage, "# Закрытая\n\nСекрет", **case)

    res = get(signed_in(student), url(offering, item))

    assert res.status_code == 404
    assert "Секрет" not in res.content.decode()


def test_a_stranger_gets_not_found_and_a_guest_goes_to_sign_in(stage):
    _, offering, _, _ = stage
    item = lecture(stage, "# Лекция")

    assert get(signed_in(actor(user=make_user().uuid)), url(offering, item)).status_code == 404
    assert get(signed_in(), url(offering, item))["Location"] == "/login"


def test_neighbouring_open_lectures_are_one_step_away(stage):
    _, offering, _, student = stage
    first = lecture(stage, "# Первая", start=-3)
    second = lecture(stage, "# Вторая", start=-2)
    lecture(stage, "# Третья", start=24)

    html = get(signed_in(student), url(offering, second)).content.decode()
    start = get(signed_in(student), url(offering, first)).content.decode()

    assert f'href="{url(offering, first)}"' in html
    assert "Следующая откроется" in html
    assert f'href="{url(offering, second)}"' in start


def test_a_lecture_is_numbered_by_the_order_of_opening(stage):
    _, offering, _, student = stage
    lecture(stage, "# Первая", start=-3)
    second = lecture(stage, "# Вторая", start=-2)

    assert "Лекция 2" in get(signed_in(student), url(offering, second)).content.decode()


def test_closed_lectures_do_not_shift_the_numbers(stage):
    _, offering, _, student = stage
    lecture(stage, "# Прошедшая", start=-100)
    item = lecture(stage, "# Текущая", start=-1)

    client = signed_in(student)

    assert "Лекция 2" in get(client, url(offering, item)).content.decode()
    listed = get(client, f"/my/courses/{offering.uuid}").content.decode()
    assert re.search(r'<span class="num">2</span>.*?Текущая', listed, re.S)
