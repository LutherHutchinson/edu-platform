"""Режим Session на странице практики, на настоящем runner (WORK-M1A-030, срез 4)."""

# фикстура env импортируется из соседнего модуля и приходит в тесты параметром
# ruff: noqa: F811

import re
import time
from uuid import uuid4

import pytest
from cluster_support import connect_as
from test_student_practice_run import close, env, run, url  # noqa: F401
from web import get, post, signed_in

from modules.assignments.models import Attempt
from modules.environments import commands as env_commands
from modules.environments.models import EnvironmentGeneration
from modules.execution.models import SQLSession

pytestmark = pytest.mark.django_db

SESSION = re.compile(r'name="session" value="([0-9a-f-]{36})"')


def start(env, client=None):
    return post(client or signed_in(env.student), url(env, "/session"), {}).content.decode()


def stop(env, sid):
    return post(signed_in(env.student), url(env, "/session/close"), {"session": sid}).content.decode()


def opened(env):
    return SESSION.search(start(env)).group(1)


def in_session(env, sid, sql):
    data = {"sql": sql, "revision": revision(), "key": str(uuid4()), "session": sid}
    return post(signed_in(env.student), url(env, "/run"), data).content.decode()


def revision():
    return Attempt.objects.get().answers.values_list("revision", flat=True).first() or ""


def count(env):
    name = EnvironmentGeneration.objects.get(environment__uuid=Attempt.objects.get().environment_id).db_name
    with connect_as(name) as conn:
        return conn.execute("SELECT count(*) FROM sink").fetchone()[0]


def test_the_page_offers_a_session(env):
    html = get(signed_in(env.student), url(env)).content.decode()

    assert f'hx-post="{url(env, "/session")}"' in html and SESSION.search(html) is None


def test_an_open_session_is_kept_across_reload_and_second_start(env, serve):
    serve()
    sid = opened(env)

    assert opened(env) == sid
    assert SESSION.search(get(signed_in(env.student), url(env)).content.decode()).group(1) == sid
    assert SQLSession.objects.count() == 1


# AC-007-03
def test_separate_runs_share_one_transaction(env, serve):
    serve()
    sid = opened(env)
    before = count(env)

    in_session(env, sid, "BEGIN")
    in_session(env, sid, "INSERT INTO sink VALUES (5)")
    inside = in_session(env, sid, "SELECT 'seen-' || id FROM sink")
    in_session(env, sid, "ROLLBACK")

    assert "seen-5" in inside and count(env) == before


# AC-009-22
def test_submission_waits_for_the_transaction_to_end(env, serve, settings):
    settings.SUBMIT_WITH_DB_ENABLED = settings.ASSESSMENT_ENABLED = True
    serve()
    sid = opened(env)
    in_session(env, sid, "BEGIN")
    attempt = Attempt.objects.get()
    data = {"sql": "SELECT 1", "revision": revision(), "attempt": str(attempt.uuid), "submit_key": "k" * 32}

    refused = post(signed_in(env.student), url(env, "/submit"), data).content.decode()

    assert "Завершите транзакцию SQL перед отправкой" in refused
    assert Attempt.objects.get().status == "in_progress"
    assert "Запрос выполнен" in in_session(env, sid, "COMMIT")


def test_closing_rolls_back_and_offers_a_new_session(env, serve):
    serve()
    sid = opened(env)
    before = count(env)
    in_session(env, sid, "BEGIN")
    in_session(env, sid, "INSERT INTO sink VALUES (5)")

    html = stop(env, sid)

    assert SESSION.search(html) is None and url(env, "/session") in html
    assert count(env) == before
    assert SQLSession.objects.get().status == "closed"


# AC-007-12
def test_an_expired_session_says_the_transaction_is_gone(env, serve, settings):
    settings.EXECUTION = {**settings.EXECUTION, "session_ttl": 1}
    serve(session_ttl=1.0)
    sid = opened(env)
    before = count(env)
    in_session(env, sid, "BEGIN")
    in_session(env, sid, "INSERT INTO sink VALUES (5)")
    time.sleep(2)

    html = in_session(env, sid, "SELECT 1")

    assert "Сессия закрыта, незавершённая транзакция отменена. Запрос не выполнен." in html
    assert 'id="session" hx-swap-oob="true"' in html and SESSION.search(html) is None
    assert count(env) == before


def test_a_foreign_session_is_not_usable(env, serve):
    serve()
    opened(env)
    SQLSession.objects.update(actor_id=env.teacher.user_uuid)
    sid = str(SQLSession.objects.get().uuid)

    html = in_session(env, sid, "SELECT 1")

    assert "Сессия закрыта" not in html and "Запрос выполнен" not in html


def test_a_closed_assignment_opens_no_session(env, serve):
    serve()
    close(env)

    html = start(env)

    assert SESSION.search(html) is None and 'role="alert"' in html
    assert not SQLSession.objects.exists()


def test_a_frozen_database_does_not_break_the_page_or_the_reset(env, serve):
    serve()
    attempt = Attempt.objects.get()
    token = uuid4()
    env_commands.freeze(env.student, attempt.environment_id, 1, token)
    client = signed_in(env.student)

    page = get(client, url(env))
    reset = post(client, url(env, "/reset"), {"generation": "1"})
    env_commands.unfreeze(env.student, attempt.environment_id, token)

    assert page.status_code == 200 and SESSION.search(page.content.decode()) is None
    assert reset.status_code == 409


def test_a_form_from_a_replaced_database_is_not_submitted(env, serve, settings):
    settings.SUBMIT_WITH_DB_ENABLED = settings.ASSESSMENT_ENABLED = True
    attempt = Attempt.objects.get()
    client = signed_in(env.student)
    assert 'name="generation" value="1"' in get(client, url(env)).content.decode()
    data = {"sql": "SELECT 1", "revision": "", "attempt": str(attempt.uuid), "submit_key": "k" * 32}

    html = post(client, url(env, "/submit"), data | {"generation": "9"}).content.decode()

    assert "Состояние попытки изменилось" in html
    assert Attempt.objects.get().status == "in_progress"
