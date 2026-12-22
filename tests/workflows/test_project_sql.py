"""WORK-M1B-004, срез 6: SQL в базе проекта, критерии Q1-Q9, Q11, Q12"""

import re
import time
from uuid import uuid4

import pytest
from cluster_support import clean_cluster, run_provision  # noqa: F401
from course_support import enroll
from people import actor, make_user
from project_support import setup
from web import get, post, signed_in

from modules.courses.models import Enrollment
from modules.environments import commands as env_commands
from modules.environments import queries as environments
from modules.environments.models import Environment
from modules.execution.models import ExecutionJob, SQLSession
from modules.projects import commands
from modules.projects.models import ProjectCheckpoint

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("clean_cluster")]

SESSION = re.compile(r'name="session" value="([0-9a-f-]{36})"')


class Stage:
    def __init__(self):
        self.offering, self.teacher, self.student = setup()
        self.project = commands.open_project(self.student, self.offering.uuid)
        self.client = signed_in(self.student)

    def url(self, tail=""):
        return f"/my/courses/{self.offering.uuid}/project{tail}"

    def env(self):
        return environments.find_project(self.student, self.project.uuid)

    def build(self):
        run_provision(self.env(), self.env().generation)

    def run(self, sql, client=None, **data):
        form = {"sql": sql, "key": str(uuid4()), "generation": self.env().generation, **data}
        return post(client or self.client, self.url("/sql/run"), form)

    def text(self, sql, **data):
        return self.run(sql, **data).content.decode()

    def begin(self):
        return SESSION.search(post(self.client, self.url("/sql/session")).content.decode()).group(1)


@pytest.fixture
def stage():
    return Stage()


@pytest.fixture
def ready(stage, serve):
    serve()
    commands.open_environment(stage.student, stage.project.uuid, "postgresql")
    stage.build()
    return stage


# Q1
def test_changes_are_kept_between_queries(ready):
    ready.text("CREATE TABLE shop (id int, name text)")
    ready.text("INSERT INTO shop VALUES (1, 'north-shop')")

    assert "<td>north-shop</td>" in ready.text("SELECT * FROM shop")


def test_the_project_page_leads_to_sql_only_when_the_database_is_ready(stage):
    before = get(stage.client, stage.url()).content.decode()
    commands.open_environment(stage.student, stage.project.uuid, "postgresql")
    waiting = get(stage.client, stage.url()).content.decode()
    stage.build()
    after = get(stage.client, stage.url()).content.decode()

    button = f'action="{stage.url("/sql")}"'
    assert button not in before and button not in waiting and button in after


# Q2
def test_everyone_but_the_enrolled_owner_is_refused(ready):
    neighbour = enroll(ready.offering, ready.teacher)
    sid = ready.begin()
    ready.text("SELECT 1")
    job = ExecutionJob.objects.get()

    for who in (actor(user=make_user().uuid), ready.teacher, neighbour):
        client = signed_in(who)
        assert get(client, ready.url("/sql")).status_code == 404
        assert get(client, ready.url(f"/sql/result/{job.uuid}")).status_code == 404
        assert ready.run("SELECT 1", client).status_code == 404
        assert post(client, ready.url("/sql/session")).status_code == 404
        assert post(client, ready.url("/sql/session/close"), {"session": sid}).status_code == 404
    assert ExecutionJob.objects.count() == 1 and SQLSession.objects.get().status == "open"


def test_a_withdrawn_owner_loses_the_page_and_the_runs(ready):
    ready.text("SELECT 1")
    job = ExecutionJob.objects.get()
    Enrollment.objects.filter(user_id=ready.student.user_uuid).update(status="withdrawn")

    assert get(ready.client, ready.url("/sql")).status_code == 404
    assert get(ready.client, ready.url(f"/sql/result/{job.uuid}")).status_code == 404
    assert ready.run("SELECT 1").status_code == 404
    assert post(ready.client, ready.url("/sql/session")).status_code == 404
    assert post(ready.client, ready.url("/sql/session/close"), {"session": str(uuid4())}).status_code == 404
    assert ExecutionJob.objects.count() == 1 and SQLSession.objects.count() == 0


def test_another_student_with_a_project_does_not_see_the_result_or_use_the_session(ready):
    other = enroll(ready.offering, ready.teacher)
    project = commands.open_project(other, ready.offering.uuid)
    env = commands.open_environment(other, project.uuid, "postgresql")
    run_provision(env, env.generation)
    client = signed_in(other)
    sid = ready.begin()
    ready.text("SELECT 'private-value'")
    job = ExecutionJob.objects.get()

    assert get(client, ready.url(f"/sql/result/{job.uuid}")).status_code == 404
    assert ready.run("SELECT 1", client, session=sid).status_code == 404
    assert post(client, ready.url("/sql/session/close"), {"session": sid}).status_code == 404
    assert SQLSession.objects.get().status == "open" and ExecutionJob.objects.count() == 1


def test_a_visitor_is_sent_to_sign_in(stage):
    page = get(signed_in(), stage.url("/sql"))
    pieces = [post(signed_in(), stage.url(tail)) for tail in ("/sql/run", "/sql/session", "/sql/session/close")]
    pieces.append(get(signed_in(), stage.url(f"/sql/result/{uuid4()}")))

    assert page.status_code == 302 and "login" in page["Location"]
    for piece in pieces:
        assert piece.status_code == 204 and "login" in piece["HX-Redirect"]


def test_without_a_project_there_is_no_page(stage):
    newcomer = enroll(stage.offering, stage.teacher)

    assert get(signed_in(newcomer), stage.url("/sql")).status_code == 404


# Q3
def test_the_database_and_the_engine_come_from_the_project(ready):
    html = ready.text("SELECT current_database()", engine="sqlite", db_name="postgres", environment=str(uuid4()))

    assert "<td>env_" in html
    assert Environment.objects.count() == 1


# Q4
def test_a_form_opened_before_a_restore_runs_nothing(ready):
    ready.text("CREATE TABLE shop (id int)")
    commands.create_checkpoint(ready.student, ready.project.uuid, "точка")
    old = ready.env().generation
    commands.restore_checkpoint(ready.student, ready.project.uuid, ProjectCheckpoint.objects.get().uuid)
    ready.build()
    jobs = ExecutionJob.objects.count()

    html = ready.text("DROP TABLE shop", generation=old)

    assert "Обновите страницу" in html and ExecutionJob.objects.count() == jobs
    assert "Строк: 0" in ready.text("SELECT * FROM shop")


@pytest.mark.parametrize("generation", ["", "x", "-1", "9" * 5000, "²"])
def test_a_broken_generation_runs_nothing(ready, generation):
    html = ready.text("SELECT 1", generation=generation)

    assert "Обновите страницу" in html and ExecutionJob.objects.count() == 0


# Q5
def test_the_page_creates_nothing_and_tells_the_state(stage):
    html = get(stage.client, stage.url("/sql")).content.decode()
    assert "ещё не открыта" in html and Environment.objects.count() == 0

    commands.open_environment(stage.student, stage.project.uuid, "postgresql")
    html = get(stage.client, stage.url("/sql")).content.decode()
    assert "готовится" in html and "<textarea" not in html


def test_nothing_runs_without_a_ready_database(stage, serve):
    serve()
    missing = post(stage.client, stage.url("/sql/run"), {"sql": "SELECT 1", "key": str(uuid4()), "generation": 1})
    commands.open_environment(stage.student, stage.project.uuid, "postgresql")
    waiting = stage.run("SELECT 1")
    session = post(stage.client, stage.url("/sql/session"))

    for resp in (missing, waiting, session):
        assert resp.status_code == 200 and 'role="alert"' in resp.content.decode()
    assert ExecutionJob.objects.count() == 0 and SQLSession.objects.count() == 0


def test_a_frozen_database_runs_nothing(ready):
    env = ready.env()
    env_commands.freeze(ready.student, env.uuid, env.generation, uuid4())

    html = ready.text("SELECT 1")
    page = get(ready.client, ready.url("/sql")).content.decode()

    assert "занята" in html and ExecutionJob.objects.count() == 0
    assert "<textarea" not in page


def test_an_empty_query_is_not_sent(ready):
    assert "Введите запрос" in ready.text("  \n")
    assert ExecutionJob.objects.count() == 0


# Q6
def test_the_same_form_runs_once(ready):
    ready.text("CREATE TABLE shop (id int)")
    key = str(uuid4())

    ready.text("INSERT INTO shop VALUES (1)", key=key)
    ready.text("INSERT INTO shop VALUES (1)", key=key)
    other = ready.text("INSERT INTO shop VALUES (2)", key=key)

    assert "ещё раз" in other and 'id="key"' in other
    assert "Строк: 1" in ready.text("SELECT * FROM shop")


# Q7
def test_the_quota_of_the_database_is_kept_and_the_way_out_is_named(ready, settings):
    quota = settings.LEARNING_DB_QUOTA
    settings.LEARNING_DB_QUOTA = 1024 * 1024
    page = get(ready.client, ready.url("/sql")).content.decode()

    html = ready.text("CREATE TABLE big AS SELECT 1 AS id")

    assert "1 МБ" in page
    assert 'role="alert"' in html and "запрос не выполнен" in html and "контрольной точки" in html
    settings.LEARNING_DB_QUOTA = quota
    assert "does not exist" in ready.text("SELECT * FROM big")


def test_a_full_database_is_freed_by_dropping_a_table(ready, settings):
    ready.text("CREATE TABLE big AS SELECT 1 AS id")
    quota = settings.LEARNING_DB_QUOTA
    settings.LEARNING_DB_QUOTA = 1024 * 1024

    page = get(ready.client, ready.url("/sql")).content.decode()
    refused, dropped = ready.text("SELECT 1"), ready.text("DROP TABLE big")

    assert "DROP TABLE" in page and "DROP TABLE" in refused
    assert 'role="alert"' not in dropped
    settings.LEARNING_DB_QUOTA = quota
    assert "does not exist" in ready.text("SELECT * FROM big")


def test_a_long_query_is_polled_until_its_result(ready, settings):
    settings.EXECUTION = {**settings.EXECUTION, "wait_ms": 1}

    html = ready.text("SELECT 'slow-value' FROM pg_sleep(0.5)")
    poll = re.search(r'hx-get="([^"]+)" hx-trigger="every 1s"', html).group(1)
    deadline = time.monotonic() + 10
    while "slow-value" not in (html := get(ready.client, poll).content.decode()):
        assert time.monotonic() < deadline, html
        time.sleep(0.1)

    assert poll.startswith(ready.url("/sql/result/")) and "every 1s" not in html


def test_a_dead_runner_is_not_blamed_on_the_query(ready, settings):
    sid = ready.begin()
    settings.RUNNER_URL = "http://127.0.0.1:9"

    ran = ready.text("SELECT 1")
    closed = post(ready.client, ready.url("/sql/session/close"), {"session": sid}).content.decode()

    assert "Это не ошибка в запросе" in ran and 'id="key"' in ran
    assert SESSION.search(closed).group(1) == sid and "Закончить сессию" in closed


def test_a_broken_key_is_refused_not_a_crash(ready):
    for key in ("", "a\x00", "k" * 5000):
        assert 'role="alert"' in ready.text("SELECT 1", key=key)
    assert ExecutionJob.objects.count() == 0


def test_the_page_does_not_promise_that_the_query_is_not_stored(ready):
    ready.text("SELECT 'kept'")

    assert ExecutionJob.objects.get().sql == "SELECT 'kept'"
    assert "на платформе не сохраняется" not in get(ready.client, ready.url("/sql")).content.decode()


# Q8
def test_values_and_errors_are_escaped(ready):
    value = ready.text("SELECT '<b>x</b>' AS v")
    error = ready.text('SELECT "<i>y</i>"')

    assert "&lt;b&gt;x" in value and "<b>x" not in value
    assert "&lt;i&gt;y" in error and "<i>y" not in error


# Q9
def test_queries_of_a_session_share_one_transaction(ready):
    ready.text("CREATE TABLE shop (id int)")
    sid = ready.begin()
    ready.text("BEGIN", session=sid)
    ready.text("INSERT INTO shop VALUES (1)", session=sid)

    inside = ready.text("SELECT * FROM shop", session=sid)
    outside = ready.text("SELECT * FROM shop")
    ready.text("ROLLBACK", session=sid)
    after = ready.text("SELECT * FROM shop")

    assert "Строк: 1" in inside and "Строк: 0" in outside and "Строк: 0" in after


def test_commit_keeps_the_changes(ready):
    ready.text("CREATE TABLE shop (id int)")
    sid = ready.begin()
    for sql in ("BEGIN", "INSERT INTO shop VALUES (1)", "COMMIT"):
        ready.text(sql, session=sid)

    assert "Строк: 1" in ready.text("SELECT * FROM shop")


def test_a_session_survives_reload_and_closing_rolls_back(ready):
    ready.text("CREATE TABLE shop (id int)")
    sid = ready.begin()
    assert ready.begin() == sid
    assert SESSION.search(get(ready.client, ready.url("/sql")).content.decode()).group(1) == sid
    ready.text("BEGIN", session=sid)
    ready.text("INSERT INTO shop VALUES (1)", session=sid)

    html = post(ready.client, ready.url("/sql/session/close"), {"session": sid}).content.decode()

    assert SESSION.search(html) is None and "Начать сессию" in html
    assert SQLSession.objects.get().status == "closed"
    assert "Строк: 0" in ready.text("SELECT * FROM shop")


def test_an_expired_session_says_the_transaction_is_gone(stage, serve, settings):
    settings.EXECUTION = {**settings.EXECUTION, "session_ttl": 1}
    serve(session_ttl=1.0)
    commands.open_environment(stage.student, stage.project.uuid, "postgresql")
    stage.build()
    sid = stage.begin()
    stage.text("BEGIN", session=sid)
    time.sleep(2)

    html = stage.text("SELECT 1", session=sid)

    assert "незавершённая транзакция отменена" in html
    assert 'id="session" hx-swap-oob="true"' in html and SESSION.search(html) is None


# Q11
def test_an_open_transaction_holds_the_checkpoint_until_it_ends(ready):
    sid = ready.begin()
    ready.text("BEGIN", session=sid)

    held = post(ready.client, ready.url("/checkpoints"), {"label": "точка"})
    ready.text("COMMIT", session=sid)
    done = post(ready.client, ready.url("/checkpoints"), {"label": "точка"})

    assert held.status_code == 409 and "незавершённая транзакция" in held.content.decode()
    assert done.status_code == 302 and ProjectCheckpoint.objects.count() == 1


# Q12
def test_actions_are_post_only_and_the_page_is_get_only(stage):
    for tail in ("/sql/run", "/sql/session", "/sql/session/close"):
        assert get(stage.client, stage.url(tail)).status_code == 405
    assert post(stage.client, stage.url("/sql")).status_code == 405
    assert post(stage.client, stage.url(f"/sql/result/{uuid4()}")).status_code == 405
