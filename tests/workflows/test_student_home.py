"""Главная студента: курсы и ближайшие сроки (WORK-M1A-018, срез 4)."""

import re
from datetime import timedelta

import pytest
from assignment_support import content, make_course, new_assignment, open_assignment, publish
from course_support import enroll, interval, make_offering, make_teacher
from django.utils import timezone
from knowledge_support import new_lecture
from people import actor, make_user
from web import get, signed_in

from modules.courses import commands as courses
from modules.courses.contracts import DeadlineScope, Target

pytestmark = pytest.mark.django_db


@pytest.fixture
def stage():
    course = make_course()
    offering = make_offering(course=course)
    teacher = make_teacher(offering)
    return course, offering, teacher, enroll(offering, teacher)


def practice(stage, title, days=None):
    course, offering, teacher, _ = stage
    author = content()
    task = new_assignment(author, course)
    publish(author, task, statement=f"# {title}")
    open_assignment(teacher, offering, task)
    if days is not None:
        scope = DeadlineScope(offering.uuid, offering.group_uuids[0])
        due = timezone.now() + timedelta(days=days)
        courses.set_deadline(teacher, scope, task.uuid, due, None, "срок", None)
    return task


def main(who):
    html = get(signed_in(who), "/login").content.decode()
    return re.search(r"<main.*?</main>", html, re.S).group(0)


def test_the_home_page_lists_own_courses(stage):
    _, offering, _, student = stage

    html = main(student)

    assert f'href="/my/courses/{offering.uuid}"' in html
    assert 'href="/courses/join"' not in html


def test_deadlines_come_nearest_first_and_past_ones_are_gone(stage):
    practice(stage, "Дальняя", days=10)
    practice(stage, "Ближняя", days=2)
    practice(stage, "Просроченная", days=-1)
    practice(stage, "Без срока")

    # в календаре недели прошедший срок виден намеренно, проверяем всё остальное
    html = re.sub(r'<section class="week".*?</section>', "", main(stage[3]), flags=re.S)

    assert html.index("Ближняя") < html.index("Дальняя")
    assert "Просроченная" not in html
    assert "Без срока" not in html


def test_only_the_five_nearest_are_shown(stage):
    for day in range(1, 8):
        practice(stage, f"Работа {day}", days=day)

    html = main(stage[3])

    assert "Работа 5" in html
    assert "Работа 6" not in html


def test_no_deadlines_is_said_plainly(stage):
    assert "Ближайших сроков нет" in main(stage[3])


def test_a_student_without_courses_is_asked_for_a_code():
    html = main(actor(user=make_user().uuid))

    assert "Курсов пока нет" in html
    assert 'href="/courses/join"' in html


def test_staff_keep_their_buttons(stage):
    _, _, teacher, _ = stage

    html = get(signed_in(teacher, mfa=True), "/login").content.decode()

    assert 'class="tile" href="/teaching"' in html
    assert "Ближайших сроков" not in html


def calendar(who, query=""):
    html = get(signed_in(who), f"/login{query}").content.decode()
    return re.search(r'<section class="week".*?</section>', html, re.S).group(0)


def days(html):
    """Дни календаря по порядку: (число, текст дня)."""
    cells = re.findall(r'<li class="day[^"]*">(.*?)</li>', html, re.S)
    return [(int(re.search(r'<span class="date">(\d+)</span>', cell).group(1)), cell) for cell in cells]


def test_the_week_shows_a_deadline_on_its_day(stage):
    due = timezone.localtime(timezone.now() + timedelta(days=7))
    practice(stage, "Через неделю", days=7)

    later = days(calendar(stage[3], "?week=1"))

    assert len(later) == 7
    assert [number for number, cell in later if "Через неделю" in cell] == [due.day]
    assert "Через неделю" not in calendar(stage[3])


def test_the_week_shows_a_lecture_opening_today(stage):
    course, offering, teacher, student = stage
    item = new_lecture(course=course.uuid, markdown="# Выборка")
    courses.set_availability(
        teacher, offering.uuid, offering.group_uuids[0], Target("lecture", item.uuid), *interval(0, 5), None
    )

    today = [cell for _, cell in days(calendar(student)) if "Сегодня" in cell]

    assert len(today) == 1
    assert "Выборка" in today[0] and "откроется" in today[0]


@pytest.mark.parametrize("query", ["?week=abc", "?week=99999999999999999999", "?week="])
def test_a_bad_week_number_does_not_break_the_page(stage, query):
    assert get(signed_in(stage[3]), f"/login{query}").status_code == 200


def test_a_course_row_names_the_next_practice(stage):
    practice(stage, "Дальняя", days=20)
    practice(stage, "Ближняя", days=3)

    assert "Далее: Ближняя" in main(stage[3])
