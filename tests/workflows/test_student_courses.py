"""«Мои курсы» и страница курса (WORK-M1A-018, срез 1)."""

import re
from datetime import datetime, timedelta

import pytest
from assignment_support import content, make_course, new_assignment, open_assignment, publish
from course_support import enroll, interval, make_offering, make_teacher
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from django.utils.formats import date_format
from knowledge_support import new_article, new_lecture
from people import actor, make_user
from web import get, signed_in

from modules.courses import commands as courses
from modules.courses.contracts import DeadlineScope, Target

pytestmark = pytest.mark.django_db

LIST = "/my/courses"


@pytest.fixture
def stage():
    course = make_course()
    offering = make_offering(2, course=course)
    teacher = make_teacher(offering)
    return course, offering, teacher, enroll(offering, teacher)


def open_target(teacher, offering, kind, uuid, group=0, window=None):
    opens, closes = window or interval(start=-1, hours=2)
    courses.set_availability(
        teacher, offering.uuid, offering.group_uuids[group], Target(kind, uuid), opens, closes, None
    )


def lecture(course, title, secret="Секретный текст"):
    return new_lecture(course=course.uuid, markdown=f"# {title}\n\n{secret}")


def page(student, offering):
    return get(signed_in(student), f"{LIST}/{offering.uuid}")


def test_a_student_sees_only_own_offerings(stage):
    _, offering, _, student = stage
    other = make_offering()

    html = get(signed_in(student), LIST).content.decode()

    assert f'href="{LIST}/{offering.uuid}"' in html
    assert str(other.uuid) not in html


def test_a_student_without_courses_is_offered_to_enter_a_code():
    html = get(signed_in(actor(user=make_user().uuid)), LIST).content.decode()

    assert 'href="/courses/join"' in html


def test_the_course_page_lists_open_materials_by_their_headings(stage):
    course, offering, teacher, student = stage
    author = content()
    task = new_assignment(author, course)
    publish(author, task, statement="# Соединения таблиц\n\nПеречислите заказы")
    open_assignment(teacher, offering, task)
    open_target(teacher, offering, "lecture", lecture(course, "Выборка данных").uuid)

    html = page(student, offering).content.decode()

    assert "Выборка данных" in html
    assert "Соединения таблиц" in html
    assert "Секретный текст" not in html
    assert "Перечислите заказы" not in html


def test_a_material_not_yet_open_shows_its_title_and_date(stage):
    course, offering, teacher, student = stage
    window = interval(start=48, hours=24)
    open_target(teacher, offering, "lecture", lecture(course, "Индексы").uuid, window=window)

    html = page(student, offering).content.decode()

    assert "Индексы" in html
    assert "Откроется" in html


def test_closed_foreign_group_and_unrelated_materials_are_not_listed(stage):
    course, offering, teacher, student = stage
    past = (timezone.now() - timedelta(days=3), timezone.now() - timedelta(days=2))
    open_target(teacher, offering, "lecture", lecture(course, "Прошедшая").uuid, window=past)
    open_target(teacher, offering, "lecture", lecture(course, "Для другой группы").uuid, group=1)
    open_target(teacher, offering, "lecture", lecture(make_course(), "Из чужого курса").uuid)
    lecture(course, "Без правила")

    html = page(student, offering).content.decode()

    for title in ("Прошедшая", "Для другой группы", "Из чужого курса", "Без правила"):
        assert title not in html


def test_a_practice_shows_the_personal_deadline(stage):
    course, offering, teacher, student = stage
    author = content()
    task = new_assignment(author, course)
    publish(author, task)
    open_assignment(teacher, offering, task)
    group = offering.group_uuids[0]
    common = timezone.make_aware(datetime(2027, 3, 1, 12))
    courses.set_deadline(teacher, DeadlineScope(offering.uuid, group), task.uuid, common, None, "срок", None)
    own = DeadlineScope(offering.uuid, group, student.user_uuid)
    courses.set_deadline(teacher, own, task.uuid, common.replace(day=15), None, "болезнь", None)

    html = page(student, offering).content.decode()

    assert "15 марта" in html
    assert "1 марта" not in html


def test_a_stranger_gets_not_found(stage):
    _, offering, _, _ = stage

    res = page(actor(user=make_user().uuid), offering)

    assert res.status_code == 404


def test_staff_are_denied_and_a_guest_goes_to_sign_in(stage):
    _, offering, teacher, _ = stage

    assert page(teacher, offering).status_code == 403
    guest = get(signed_in(), LIST)
    assert (guest.status_code, guest["Location"]) == (302, "/login")


def test_the_menu_leads_to_the_courses(stage):
    _, _, teacher, student = stage

    assert f'href="{LIST}"' in get(signed_in(student), "/login").content.decode()
    assert f'href="{LIST}"' not in get(signed_in(teacher), "/login").content.decode()


def deadline(teacher, offering, task, days):
    scope = DeadlineScope(offering.uuid, offering.group_uuids[0])
    due = timezone.now() + timedelta(days=days)
    courses.set_deadline(teacher, scope, task.uuid, due, None, "срок", None)


def practice(stage, title, window, days):
    course, offering, teacher, _ = stage
    author = content()
    task = new_assignment(author, course)
    publish(author, task, statement=f"# {title}")
    open_assignment(teacher, offering, task, window=window)
    deadline(teacher, offering, task, days)
    return task


def test_access_closing_before_the_deadline_is_said(stage):
    _, offering, _, student = stage
    window = (timezone.now() - timedelta(days=1), timezone.now() + timedelta(days=2))
    practice(stage, "Короткое окно", window, days=7)

    assert "доступ до" in page(student, offering).content.decode()


def test_a_closed_practice_with_a_future_deadline_stays_listed(stage):
    _, offering, _, student = stage
    past = (timezone.now() - timedelta(days=3), timezone.now() - timedelta(days=1))
    practice(stage, "Уже закрыта", past, days=5)
    practice(stage, "Давно прошла", past, days=-2)

    html = page(student, offering).content.decode()
    home = get(signed_in(student), "/login").content.decode()

    assert "Уже закрыта" in html and "Закрыта" in html
    assert "Давно прошла" not in html
    assert "Уже закрыта" in home and "доступ закрыт" in home


@pytest.mark.parametrize(
    ("markdown", "title"),
    [
        ("# Язык C#", "Язык C#"),
        ("Название\n===\n\nТекст", "Название"),
        ("## SQL `SELECT` и **JOIN**", "SQL SELECT и JOIN"),
    ],
)
def test_a_title_is_read_as_markdown(stage, markdown, title):
    course, offering, teacher, student = stage
    item = new_lecture(course=course.uuid, markdown=markdown)
    open_target(teacher, offering, "lecture", item.uuid)

    assert f"<b>{title}</b>" in page(student, offering).content.decode()


def test_open_buttons_name_their_material(stage):
    course, offering, teacher, student = stage
    open_target(teacher, offering, "lecture", lecture(course, "Выборка").uuid)

    assert 'aria-label="Открыть лекцию «Выборка»"' in page(student, offering).content.decode()


@pytest.mark.parametrize("url", ["/login", "/my/courses/{offering}", "/reference"])
def test_queries_do_not_grow_with_the_number_of_materials(stage, url):
    course, offering, teacher, student = stage
    client = signed_in(student)
    url = url.format(offering=offering.uuid)

    def add():
        open_target(teacher, offering, "lecture", lecture(course, "Лекция").uuid)
        practice(stage, "Практика", None, days=3)
        new_article()

    def count():
        with CaptureQueriesContext(connection) as seen:
            assert get(client, url).status_code == 200
        return len(seen)

    add()
    one = count()
    add()
    add()

    assert count() == one


def test_the_course_card_names_the_nearest_deadline(stage):
    _, _, _, student = stage
    practice(stage, "Дальняя", None, days=20)
    near = timezone.now() + timedelta(days=3)
    practice(stage, "Ближняя", None, days=3)

    html = get(signed_in(student), LIST).content.decode()

    assert f"ближайший срок: {date_format(timezone.localtime(near), 'j E')}" in html


def test_a_course_card_without_deadlines_says_nothing_about_them(stage):
    _, _, _, student = stage

    assert "ближайший срок" not in get(signed_in(student), LIST).content.decode()


def test_course_tabs_narrow_the_list(stage):
    course, offering, teacher, student = stage
    open_target(teacher, offering, "lecture", lecture(course, "Выборка").uuid)
    practice(stage, "Задачи", None, days=3)
    client = signed_in(student)

    def titles(query):
        html = get(client, f"{LIST}/{offering.uuid}{query}").content.decode()
        panel = re.search(r'<section class="panel structure">.*?</section>', html, re.S).group(0)
        return re.findall(r"<b>(.*?)</b>", panel)

    assert titles("") == ["Выборка", "Задачи"]
    assert titles("?tab=lectures") == ["Выборка"]
    assert titles("?tab=practices") == ["Задачи"]
    assert titles("?tab=нет") == ["Выборка", "Задачи"]
