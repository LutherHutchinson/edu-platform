"""Страница практики: условие, «Начать», состояние учебной базы (WORK-M1A-019, срез 2)."""

from datetime import timedelta

import pytest
from assignment_support import attempt_setup
from course_support import interval
from django.utils import timezone
from knowledge_support import new_lecture
from web import get, post, signed_in

from modules.assignments.models import Attempt
from modules.courses import commands as courses
from modules.courses.contracts import DeadlineScope, Target
from modules.environments.models import Environment

pytestmark = pytest.mark.django_db

STATEMENT = "# Выборка данных\n\nВыберите всех. <script>alert(1)</script>"


@pytest.fixture
def env():
    return attempt_setup(statement=STATEMENT)


def url(env, tail=""):
    return f"/my/courses/{env.offering.uuid}/practices/{env.assignment.uuid}{tail}"


def page(env, who=None):
    res = get(signed_in(who or env.student), url(env))
    return res.status_code, res.content.decode()


def start(env, **kw):
    return post(signed_in(env.student, **kw), url(env, "/start"))


def set_environment(status):
    Environment.objects.update(status=status)


def close(env):
    target = Target("assignment", env.assignment.uuid)
    window = interval(start=-3, hours=1)
    courses.set_availability(env.teacher, env.offering.uuid, env.offering.group_uuids[0], target, *window, 1)


def test_an_open_practice_shows_the_statement_deadline_and_start(env):
    scope = DeadlineScope(env.offering.uuid, env.offering.group_uuids[0])
    due = timezone.now() + timedelta(days=5)
    courses.set_deadline(env.teacher, scope, env.assignment.uuid, due, None, "срок", None)

    status, html = page(env)

    assert status == 200
    assert "<h1>Выборка данных</h1>" in html and html.count("<h1>") == 1
    assert "<script>alert" not in html and "&lt;script&gt;" in html
    assert "<dd>0 из 3 использовано</dd>" in html and "Не начато" in html
    assert "MSK" in html and "срок" in html
    assert f'action="{url(env, "/start")}"' in html


def test_a_closed_or_foreign_practice_is_not_found(env):
    stranger = attempt_setup().student

    assert page(env, who=stranger)[0] == 404
    close(env)
    assert page(env)[0] == 404
    assert start(env).status_code == 404
    assert not Attempt.objects.exists()


def test_a_guest_is_sent_to_sign_in(env):
    res = get(signed_in(), url(env))

    assert (res.status_code, res["Location"]) == (302, "/login")


def test_start_creates_one_attempt_and_waits_for_the_database(env):
    assert start(env)["Location"] == url(env)
    start(env)

    _, html = page(env)

    assert Attempt.objects.count() == 1
    assert f'hx-get="{url(env, "/state")}"' in html
    assert "Готовим учебную базу" in html
    assert "js/htmx.min.js" in html and "allowEval" in html


def test_start_needs_a_csrf_token(env):
    res = start(env, enforce_csrf_checks=True)

    assert res.status_code == 403
    assert not Attempt.objects.exists()


def test_the_state_fragment_reloads_the_page_when_the_database_is_ready(env):
    start(env)
    client = signed_in(env.student)

    waiting = get(client, url(env, "/state"))
    set_environment("ready")
    ready = get(client, url(env, "/state"))

    assert "every 2s" in waiting.content.decode() and "HX-Refresh" not in waiting
    assert "<html" not in waiting.content.decode()
    assert ready["HX-Refresh"] == "true"
    assert 'id="solution"' in page(env)[1]


def test_a_failed_database_is_said_and_not_polled(env):
    start(env)
    set_environment("failed")

    _, html = page(env)

    assert "Не удалось подготовить учебную базу" in html
    assert "hx-get" not in html


def test_the_state_of_a_missing_attempt_is_not_found(env):
    client = signed_in(env.student)
    assert get(client, url(env, "/state")).status_code == 404
    start(env)

    assert get(signed_in(attempt_setup().student), url(env, "/state")).status_code == 404
    guest = get(signed_in(), url(env, "/state"))
    assert guest["HX-Redirect"] == "/login"


def test_a_closed_practice_with_an_attempt_stays_readable(env):
    start(env)
    set_environment("ready")
    close(env)

    status, html = page(env)

    assert status == 200
    assert "Доступ закрыт" in html and "Выборка данных" in html
    assert "/start" not in html


def test_a_new_attempt_is_offered_after_a_submitted_one(env):
    start(env)
    Attempt.objects.update(status="submitted")

    assert "Начать новую попытку" in page(env)[1]


def test_no_attempts_left_means_no_start_button(env):
    for _ in range(3):
        start(env)
        Attempt.objects.update(status="submitted")

    _, html = page(env)

    assert "<dd>3 из 3 использовано</dd>" in html and "/start" not in html
    res = start(env)
    assert res.status_code == 409 and "Попытки закончились" in res.content.decode()


def test_the_course_page_links_to_the_practice(env):
    html = get(signed_in(env.student), f"/my/courses/{env.offering.uuid}").content.decode()

    assert f'href="{url(env)}"' in html


def test_a_lecture_page_links_to_the_practice(env):
    item = new_lecture(course=env.course.uuid, markdown="# Лекция")
    window = interval(start=-1, hours=2)
    target = Target("lecture", item.uuid)
    courses.set_availability(env.teacher, env.offering.uuid, env.offering.group_uuids[0], target, *window, None)

    page_url = f"/my/courses/{env.offering.uuid}/lectures/{item.uuid}"
    html = get(signed_in(env.student), page_url).content.decode()

    assert f'href="{url(env)}"' in html


def test_the_course_page_keeps_a_link_to_a_started_closed_practice(env):
    link = f'href="{url(env)}"'
    start(env)
    scope = DeadlineScope(env.offering.uuid, env.offering.group_uuids[0])
    courses.set_deadline(
        env.teacher, scope, env.assignment.uuid, timezone.now() - timedelta(hours=1), None, "срок", None
    )
    close(env)

    html = get(signed_in(env.student), f"/my/courses/{env.offering.uuid}").content.decode()

    assert link in html and "Закрыта" in html
