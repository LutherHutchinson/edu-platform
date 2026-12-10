"""Черновик и запуск SQL на странице практики, на настоящем runner (WORK-M1A-019, срез 3)."""

import re
import time
from uuid import uuid4

import pytest
from assignment_support import attempt_setup
from course_support import interval
from runner_env import SCRIPT
from web import get, post, signed_in

from modules.assignments import commands as attempts
from modules.assignments.models import Attempt, AttemptAnswer
from modules.courses import commands as courses
from modules.courses.contracts import Target
from modules.environments.contracts import READY
from modules.environments.models import Environment, EnvironmentGeneration
from modules.environments.provisioner import PostgresProvisioner
from modules.execution import commands as execution
from modules.execution.contracts import ExecutionRef
from modules.execution.exceptions import RateLimited
from modules.execution.models import ExecutionJob

pytestmark = pytest.mark.django_db


@pytest.fixture
def env():
    """Начатая попытка с настоящей базой в учебном кластере."""
    stage = attempt_setup()
    ref = attempts.start_attempt(stage.student, stage.offering.uuid, stage.assignment.uuid)
    prov = PostgresProvisioner()
    db = EnvironmentGeneration.objects.get(environment__uuid=ref.environment_uuid, number=1).db_name
    prov.create(db, SCRIPT)
    Environment.objects.filter(uuid=ref.environment_uuid).update(status=READY)
    yield stage
    prov.drop(db)


def url(env, tail=""):
    return f"/my/courses/{env.offering.uuid}/practices/{env.assignment.uuid}{tail}"


def send(env, tail, sql, revision="", key=None, client=None):
    data = {"sql": sql, "revision": revision, "key": key or str(uuid4())}
    return post(client or signed_in(env.student), url(env, tail), data).content.decode()


def run(env, sql, **kw):
    return send(env, "/run", sql, **kw)


def drafts():
    return list(AttemptAnswer.objects.values_list("content", "revision"))


def close(env):
    target = Target("assignment", env.assignment.uuid)
    window = interval(start=-3, hours=1)
    courses.set_availability(env.teacher, env.offering.uuid, env.offering.group_uuids[0], target, *window, 1)


def test_the_ready_page_has_an_editor_with_the_draft(env):
    send(env, "/draft", "SELECT 1 -- </textarea><script>")

    html = get(signed_in(env.student), url(env)).content.decode()

    assert "SELECT 1 -- &lt;/textarea&gt;&lt;script&gt;" in html
    assert "Черновик" in html and "Сохранён " in html and "В работе" in html
    assert f'hx-post="{url(env, "/run")}"' in html and f'hx-post="{url(env, "/draft")}"' in html
    assert re.search(r'name="revision" value="1"', html)
    assert re.search(r'name="key" value="[0-9a-f-]{36}"', html)
    assert 'type="submit"' not in html.split('id="solution"')[1].split("</form>")[0]


def test_a_draft_is_saved_with_a_new_revision(env):
    first = send(env, "/draft", "SELECT 1\r\nFROM t")
    second = send(env, "/draft", "SELECT 2", revision="1")

    assert "Черновик сохранён" in first and 'name="revision" value="1" hx-swap-oob="true"' in first
    assert 'value="2"' in second
    assert drafts() == [("SELECT 2", 2)]
    assert not ExecutionJob.objects.exists()


def test_a_stale_draft_does_not_overwrite_the_newer_one(env):
    send(env, "/draft", "SELECT 1")
    send(env, "/draft", "SELECT 2", revision="1")

    html = run(env, "SELECT 3", revision="1")

    assert "изменён в другой вкладке" in html
    assert drafts() == [("SELECT 2", 2)]
    assert not ExecutionJob.objects.exists()


def test_a_run_shows_the_table_and_keeps_the_draft(env, serve):
    serve()

    html = run(env, "SELECT id, s FROM t ORDER BY id")

    assert "<th>id</th>" in html and "<td>north</td>" in html
    assert '<td><span class="null">NULL</span></td>' in html
    assert "Строк: 2" in html
    assert drafts() == [("SELECT id, s FROM t ORDER BY id", 1)]
    assert 'id="key"' in html and 'hx-swap-oob="true"' in html


def test_a_repeated_send_runs_once(env, serve):
    serve()
    key = str(uuid4())

    first = run(env, "SELECT 41 + 1", key=key)
    again = run(env, "SELECT 41 + 1", key=key)

    assert "<td>42</td>" in first and "<td>42</td>" in again
    assert ExecutionJob.objects.count() == 1


def test_empty_and_truncated_results_are_said(env, serve, settings):
    serve()
    settings.EXECUTION = {**settings.EXECUTION, "max_rows": 1}

    assert "Строк: 0" in run(env, "SELECT id FROM t WHERE false")
    assert "Показаны не все строки" in run(env, "SELECT id FROM t", revision="1")


def test_an_sql_error_shows_the_database_message(env, serve):
    serve()

    html = run(env, 'SELECT "<b>" FROM t')

    assert "Ошибка в запросе" in html and "does not exist" in html
    assert "<b>" not in html


def test_an_unreachable_runner_is_not_called_an_sql_error(env, settings):
    settings.RUNNER_URL = "http://127.0.0.1:9"

    html = run(env, "SELECT 1")

    assert "не ошибка в запросе" in html and "Ошибка в запросе" not in html


def test_a_slow_query_is_polled_until_done(env, serve, settings):
    serve()
    settings.EXECUTION = {**settings.EXECUTION, "wait_ms": 100}

    html = run(env, "SELECT pg_sleep(1), 7 AS x")

    found = re.search(r'hx-get="([^"]+/result/[^"]+)"', html)
    assert found and "Запрос выполняется" in html
    end = time.monotonic() + 10
    while "<td>7</td>" not in html and time.monotonic() < end:
        time.sleep(0.2)
        html = get(signed_in(env.student), found[1]).content.decode()
    assert "<td>7</td>" in html and "hx-get" not in html


def test_a_foreign_result_is_not_found(env, serve):
    serve()
    run(env, "SELECT 1")
    result = url(env, f"/result/{ExecutionJob.objects.get().uuid}")

    assert get(signed_in(attempt_setup().student), result).status_code == 404
    assert get(signed_in(), result)["HX-Redirect"] == "/login"


def test_a_closed_assignment_takes_no_runs_or_drafts(env):
    send(env, "/draft", "SELECT 1")
    close(env)

    assert "Доступ к заданию закрыт" in run(env, "SELECT 1", revision="1")
    assert "Доступ к заданию закрыт" in send(env, "/draft", "SELECT 2", revision="1")
    assert drafts() == [("SELECT 1", 1)]
    assert not ExecutionJob.objects.exists()
    html = get(signed_in(env.student), url(env)).content.decode()
    assert "readonly" in html and "hx-post" not in html


def test_a_submitted_attempt_takes_no_runs(env):
    send(env, "/draft", "SELECT 1")
    Attempt.objects.update(status="submitted")

    assert "Эта попытка уже отправлена" in run(env, "SELECT 1", revision="1")
    assert not ExecutionJob.objects.exists()


@pytest.mark.parametrize("sql, text", [("   ", "Введите запрос"), ("SELECT '\x00'", "Не получилось")])
def test_a_bad_query_is_explained(env, sql, text):
    assert text in run(env, sql)
    assert not ExecutionJob.objects.exists()


def test_a_busy_runner_and_an_unknown_outcome_are_said(env, monkeypatch):
    def busy(*args):
        raise RateLimited("runner is busy")

    monkeypatch.setattr(execution, "run", busy)
    assert "слишком много запросов" in run(env, "SELECT 1")

    monkeypatch.setattr(execution, "run", lambda *args: ExecutionRef(uuid4(), "unknown", None))
    html = run(env, "SELECT 1", revision="1")
    assert "Исход запроса неизвестен" in html and "load delay" not in html


def test_a_run_needs_a_post_with_a_csrf_token(env):
    client = signed_in(env.student, enforce_csrf_checks=True)

    assert post(client, url(env, "/run"), {"sql": "SELECT 1"}).status_code == 403
    assert get(signed_in(env.student), url(env, "/run")).status_code == 405
    assert get(signed_in(), url(env, "/run")).status_code == 405
    assert not ExecutionJob.objects.exists()


def test_a_guest_or_a_stranger_cannot_run(env):
    guest = post(signed_in(), url(env, "/run"), {"sql": "SELECT 1"})
    stranger = post(signed_in(attempt_setup().student), url(env, "/run"), {"sql": "SELECT 1"})

    assert guest["HX-Redirect"] == "/login"
    assert stranger.status_code == 404
    assert not ExecutionJob.objects.exists() and not drafts()
