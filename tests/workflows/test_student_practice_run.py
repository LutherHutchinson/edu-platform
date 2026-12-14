"""Черновик и запуск SQL на странице практики, на настоящем runner (WORK-M1A-019, срез 3)."""

import json
import re
import time
from uuid import uuid4

import pytest
from assignment_support import attempt_setup
from course_support import ADMIN, interval
from runner_env import SCRIPT
from submit_support import hours, set_due
from web import get, post, signed_in

from modules.assignments import commands as attempts
from modules.assignments import queries
from modules.assignments.exceptions import NotFound, SubmissionPending
from modules.assignments.models import Attempt, AttemptAnswer
from modules.audit import queries as audit
from modules.audit.contracts import ObjectRef
from modules.courses import commands as courses
from modules.courses.contracts import DeadlineScope, Target
from modules.courses.models import Enrollment
from modules.environments import queries as environments
from modules.environments.contracts import READY, TableRef
from modules.environments.models import Environment, EnvironmentGeneration
from modules.environments.provisioner import PostgresProvisioner
from modules.execution import commands as execution
from modules.execution.contracts import ExecutionRef
from modules.execution.exceptions import RateLimited, VersionConflict
from modules.execution.models import ExecutionJob
from workflows import practice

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


def test_the_editor_page_loads_sql_highlighting(env):
    html = get(signed_in(env.student), url(env)).content.decode()

    assert "js/sql_editor.js" in html


def test_the_editor_page_gets_table_names_of_the_database(env, monkeypatch):
    refs = (TableRef("field", ("id", "</script>")),)
    monkeypatch.setattr(environments, "catalog", lambda actor, environment: refs)

    html = get(signed_in(env.student), url(env)).content.decode()

    data = re.search(r'<script id="sql-tables" type="application/json">(.*?)</script>', html).group(1)
    assert json.loads(data) == {"field": ["id", "</script>"]}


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


def test_a_too_long_query_keeps_the_form_usable(env):
    html = run(env, "SELECT 1 --" + "x" * 100_000)

    assert "Не получилось" in html
    assert 'name="revision" value="1" hx-swap-oob="true"' in html and 'id="key"' in html
    assert not ExecutionJob.objects.exists()


def test_a_changed_database_is_not_called_a_changed_draft(env, monkeypatch):
    def moved(*args):
        raise VersionConflict("generation is not current")

    monkeypatch.setattr(execution, "run", moved)
    html = run(env, "SELECT 1")

    assert "База задания обновилась" in html and "другой вкладке" not in html


def test_fractions_keep_the_database_notation(env, serve):
    serve()

    html = run(env, "SELECT 1.5::float8 AS f, 2.50::numeric AS n")

    assert "<td>1.5</td>" in html and "<td>2.50</td>" in html


def test_a_timeout_is_not_called_a_cancel(env, serve, settings):
    serve()
    settings.EXECUTION = {**settings.EXECUTION, "timeout_ms": 200}

    html = run(env, "SELECT pg_sleep(3)")

    assert "лимит времени" in html and "Запрос отменён" not in html


def test_a_nul_inside_a_result_does_not_break_the_page(env, serve):
    serve()

    html = run(env, "SELECT '\"\\u0000\"'::json AS j")

    assert "<th>j</th>" in html and "Строк: 1" in html


def test_a_result_belongs_to_the_attempt_in_the_url(env, serve):
    serve()
    run(env, "SELECT 1")
    job = ExecutionJob.objects.get().uuid
    elsewhere = f"/my/courses/{uuid4()}/practices/{uuid4()}/result/{job}"

    assert get(signed_in(env.student), elsewhere).status_code == 404
    Enrollment.objects.filter(user_id=env.student.user_uuid).update(status="withdrawn")
    assert get(signed_in(env.student), url(env, f"/result/{job}")).status_code == 404


@pytest.mark.parametrize("tail", ["/draft", "/run"])
def test_an_expelled_student_writes_nothing(env, tail):
    Enrollment.objects.filter(user_id=env.student.user_uuid).update(status="withdrawn")

    res = post(signed_in(env.student), url(env, tail), {"sql": "SELECT 1", "revision": "", "key": "k"})

    assert res.status_code == 404
    assert drafts() == [] and not ExecutionJob.objects.exists()


def test_a_draft_needs_a_csrf_token(env):
    client = signed_in(env.student, enforce_csrf_checks=True)

    assert post(client, url(env, "/draft"), {"sql": "SELECT 1"}).status_code == 403
    assert drafts() == []


def test_a_forged_revision_is_not_a_server_error(env):
    assert "другой вкладке" not in send(env, "/draft", "SELECT 1", revision="9" * 5000)
    assert drafts() == [("SELECT 1", 1)]


def test_a_running_query_keeps_being_polled(env, monkeypatch):
    monkeypatch.setattr(execution, "run", lambda *args: ExecutionRef(uuid4(), "running", None))

    assert 'hx-trigger="every 1s"' in run(env, "SELECT 1")


# WORK-CR-010
DEDUCTION = {"percent_per_day": 10, "max_penalty": 50}
KEPT = "a" * 64


def keep_time(at):
    Attempt.objects.update(submit_accepted_at=at, submit_content_hash=KEPT)


def overdue(env, policy=True):
    set_due(env, hours(-1))
    if policy:
        attempts.set_late_policy(env.teacher, env.offering.uuid, env.assignment.uuid, "deduction", DEDUCTION, None)
    keep_time(hours(-2))


def kept():
    return Attempt.objects.get().submit_accepted_at


def confirmed(env, sql="SELECT 1", risk="later", key=None):
    # предупреждение черновик не сохраняет, в форме остаётся прежняя ревизия
    data = {"sql": sql, "revision": "", "key": key or str(uuid4()), "confirm_late": risk}
    return post(signed_in(env.student), url(env, "/run"), data).content.decode()


@pytest.mark.parametrize(
    ("policy", "warning"),
    [(True, "будет считаться сданной позже"), (False, "отправить будет уже нельзя")],
)
def test_the_first_run_after_the_deadline_only_warns(env, policy, warning):
    overdue(env, policy)

    html = run(env, "SELECT 1")

    risk = "later" if policy else "never"
    assert warning in html and f'"confirm_late": "{risk}"' in html
    assert "Время не вернётся, даже если запрос не выполнится" in html
    assert kept() is not None and not ExecutionJob.objects.exists()


def test_a_confirmed_run_starts_the_query_and_drops_the_kept_time(env):
    overdue(env)
    run(env, "SELECT 1")

    html = confirmed(env)

    assert "сданной позже" not in html and ExecutionJob.objects.count() == 1
    assert kept() is None and Attempt.objects.get().submit_content_hash == ""
    attempt = Attempt.objects.get()
    events = audit.events_for(ADMIN, ObjectRef("attempt", attempt.uuid))
    assert "assignment.submit_time_dropped" in [e.action for e in events]


@pytest.mark.parametrize("case", ["before_due", "nothing_kept", "no_deadline"])
def test_no_warning_without_something_to_lose(env, case):
    if case == "before_due":
        set_due(env, hours(1))
        keep_time(hours(-2))
    elif case == "nothing_kept":
        set_due(env, hours(-1))
    else:
        keep_time(hours(-2))
    before = kept()

    html = run(env, "SELECT 1")

    assert "confirm_late" not in html and ExecutionJob.objects.count() == 1
    assert kept() == before


def test_a_submitted_work_is_not_warned_about(env):
    overdue(env)
    Attempt.objects.update(status="submitted")

    html = run(env, "SELECT 1")

    assert "confirm_late" not in html and "сданной позже" not in html
    assert kept() is not None and not ExecutionJob.objects.exists()


def test_the_warning_leaves_the_draft_as_it_was(env):
    send(env, "/draft", "SELECT 2")
    overdue(env)

    html = run(env, "SELECT 1", revision="1")

    assert "confirm_late" in html and drafts() == [("SELECT 2", 1)]


@pytest.mark.parametrize("case", ["too_long", "frozen", "not_ready"])
def test_a_run_that_cannot_start_keeps_the_time(env, case):
    send(env, "/draft", "SELECT 2")
    overdue(env)
    sql = "SELECT '" + "x" * 100_000 + "'" if case == "too_long" else "SELECT 1"
    if case == "frozen":
        Environment.objects.update(frozen_by=uuid4(), frozen_at=hours(0))
    elif case == "not_ready":
        Environment.objects.update(status="resetting")

    data = {"sql": sql, "revision": "1", "key": str(uuid4()), "confirm_late": "later"}
    post(signed_in(env.student), url(env, "/run"), data)

    assert kept() is not None and drafts() == [("SELECT 2", 1)]
    assert not ExecutionJob.objects.exists()


def pass_the_cutoff(env):
    scope = DeadlineScope(env.offering.uuid, env.offering.group_uuids[0], None)
    courses.set_deadline(env.teacher, scope, env.assignment.uuid, hours(-1), hours(-0.5), "срок", 1)


def confirmed_over_draft(env, revision="1"):
    data = {"sql": "SELECT 3", "revision": revision, "key": str(uuid4()), "confirm_late": "later"}
    return post(signed_in(env.student), url(env, "/run"), data).content.decode()


def assert_warned_again(html):
    assert "отправить будет уже нельзя" in html and '"confirm_late": "never"' in html
    assert kept() is not None and drafts() == [("SELECT 2", 1)]
    assert not ExecutionJob.objects.exists()


def test_a_worse_outcome_than_the_shown_one_warns_again(env):
    send(env, "/draft", "SELECT 2")
    overdue(env)
    pass_the_cutoff(env)

    assert_warned_again(confirmed_over_draft(env))


def test_the_cutoff_passing_right_before_the_drop_warns_again(env, monkeypatch):
    send(env, "/draft", "SELECT 2")
    overdue(env)
    drop = attempts.drop_submit_time

    def after_the_cutoff(*args):
        pass_the_cutoff(env)
        return drop(*args)

    monkeypatch.setattr(attempts, "drop_submit_time", after_the_cutoff)

    assert_warned_again(confirmed_over_draft(env))


def test_a_draft_conflict_does_not_cost_the_kept_time(env):
    send(env, "/draft", "SELECT 2")
    overdue(env)

    html = confirmed_over_draft(env, revision="7")

    assert "другой вкладке" in html and kept() is not None
    assert drafts() == [("SELECT 2", 1)] and not ExecutionJob.objects.exists()


def test_a_time_kept_again_before_the_query_is_not_run_over(env, monkeypatch):
    overdue(env)
    real = practice.run_sql

    def failed_again(*args):
        keep_time(hours(-2))
        return real(*args)

    monkeypatch.setattr(practice, "run_sql", failed_again)

    html = confirmed(env)

    assert "confirm_late" in html and kept() is not None
    assert not ExecutionJob.objects.exists()


def test_a_used_key_does_not_cost_the_kept_time(env):
    key = str(uuid4())
    run(env, "SELECT 1", key=key)
    overdue(env)

    html = confirmed(env, "SELECT 2", key=key)

    assert "Страница устарела" in html and kept() is not None
    assert ExecutionJob.objects.count() == 1


def test_the_next_submission_after_confirming_counts_as_new(env):
    overdue(env)
    run(env, "SELECT 1")
    confirmed(env)

    ref = queries.get_attempt(env.student, env.offering.uuid, env.assignment.uuid)

    assert queries.late_run_risk(env.student, ref.ref.uuid) is None


def test_only_the_owner_learns_about_or_drops_the_kept_time(env):
    overdue(env)
    attempt = Attempt.objects.get().uuid

    for stranger in (env.teacher, env.author):
        with pytest.raises(NotFound):
            queries.late_run_risk(stranger, attempt)
        with pytest.raises(NotFound):
            attempts.drop_submit_time(stranger, attempt, "later")

    assert kept() is not None


def test_the_page_still_opens_for_the_student(env):
    overdue(env)

    assert get(signed_in(env.student), url(env)).status_code == 200


def test_the_page_says_why_the_run_waits_for_the_submission(env, monkeypatch):
    def pending(actor, attempt):
        raise SubmissionPending("a submission with this database is not finished")

    monkeypatch.setattr(queries, "late_run_risk", pending)

    html = run(env, "SELECT 1")

    assert "Отправка работы с этой базой ещё не завершена" in html and not ExecutionJob.objects.exists()
    assert "Текст запроса не сохранён" in html


def test_a_database_over_quota_is_explained(env, serve, settings):
    serve()
    settings.LEARNING_DB_QUOTA = 1_000_000

    html = run(env, "SELECT 1")

    assert "запрос не выполнен" in html and "квота 1 МБ" in html
    assert "Сбросить базу" in html and "Ошибка в запросе" not in html
