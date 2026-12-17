"""Страница SQL-песочницы студента с выбором СУБД (WORK-M1B-002, срез 6)."""

import re
from uuid import uuid4

import pytest
from assignment_support import attempt_setup
from runner_env import SCRIPT
from web import get, post, signed_in

from modules.environments.contracts import POSTGRESQL, READY, SANDBOX, SQLITE
from modules.environments.models import Environment, EnvironmentGeneration, Workspace
from modules.environments.provisioner import PostgresProvisioner

pytestmark = pytest.mark.django_db


@pytest.fixture
def stage():
    return attempt_setup()


def url(stage, tail="", engine=None):
    base = f"/my/courses/{stage.offering.uuid}/sandbox{tail}"
    return f"{base}?engine={engine}" if engine is not None else base


def sandboxes():
    return list(Workspace.objects.filter(kind=SANDBOX).values_list("engine", flat=True))


def test_the_page_opens_postgresql_by_default_and_shows_both_engines(stage):
    html = get(signed_in(stage.student), url(stage)).content.decode()

    assert "PostgreSQL 18" in html and "SQLite 3.46.1" in html
    assert sandboxes() == [POSTGRESQL]
    assert re.search(r'<button[^>]*name="engine"[^>]*value="sqlite"', html)


def test_the_chosen_engine_opens_its_own_sandbox(stage):
    client = signed_in(stage.student)

    get(client, url(stage, engine="sqlite"))
    get(client, url(stage, engine="postgresql"))
    get(client, url(stage, engine="sqlite"))

    assert sorted(sandboxes()) == [POSTGRESQL, SQLITE]


@pytest.mark.parametrize("engine", ["oracle", "SQLite", "", "sqlite ", "postgresql,sqlite"])
def test_an_unknown_engine_is_not_found_and_creates_nothing(stage, engine):
    resp = get(signed_in(stage.student), url(stage, engine=engine))

    assert resp.status_code == 404
    assert sandboxes() == []


def test_a_stranger_gets_not_found_and_no_sandbox(stage):
    other = attempt_setup()

    resp = get(signed_in(other.student), url(stage))

    assert resp.status_code == 404
    assert sandboxes() == []


def test_a_signed_out_visitor_is_sent_to_sign_in(stage):
    resp = get(signed_in(), url(stage))

    assert resp.status_code == 302
    assert Workspace.objects.count() == 0


def test_a_new_sandbox_reports_that_the_database_is_preparing(stage):
    html = get(signed_in(stage.student), url(stage)).content.decode()

    assert "готовим" in html.lower()
    assert 'hx-post="' + url(stage, "/run") + '"' not in html


@pytest.fixture
def database(stage):
    """Готовая песочница PostgreSQL с настоящей базой в учебном кластере."""
    client = signed_in(stage.student)
    get(client, url(stage))
    env = Environment.objects.get(workspace__kind=SANDBOX)
    db = EnvironmentGeneration.objects.get(environment=env, number=1).db_name
    prov = PostgresProvisioner()
    prov.create(db, SCRIPT)
    Environment.objects.filter(pk=env.pk).update(status=READY)
    yield client
    prov.drop(db)


def run(client, stage, sql, engine=POSTGRESQL):
    data = {"sql": sql, "engine": engine, "key": str(uuid4())}
    return post(client, url(stage, "/run"), data)


def test_the_ready_page_has_an_editor_and_a_run_button(stage, database):
    html = get(database, url(stage)).content.decode()

    assert '<textarea id="sql"' in html
    assert f'hx-post="{url(stage, "/run")}"' in html
    assert "Не влияет на оценку" in html


def test_a_query_runs_in_the_chosen_sandbox(stage, database, serve):
    serve()
    resp = run(database, stage, "SELECT 40 + 2 AS answer")

    assert resp.status_code == 200
    html = resp.content.decode()
    assert "answer" in html and "42" in html


def test_an_empty_query_is_refused_in_words(stage, database):
    html = run(database, stage, "   ").content.decode()

    assert "Введите запрос" in html


def test_a_sql_error_is_shown_as_an_error_of_the_query(stage, database, serve):
    serve()
    html = run(database, stage, "SELEC 1").content.decode()

    assert "Ошибка в запросе" in html


def test_run_in_a_sandbox_that_is_not_ready_says_so(stage):
    client = signed_in(stage.student)
    get(client, url(stage))

    html = run(client, stage, "SELECT 1").content.decode()

    assert "готов" in html.lower() or "недоступна" in html.lower()


def test_run_rejects_an_unknown_engine(stage, database):
    resp = run(database, stage, "SELECT 1", engine="oracle")

    assert resp.status_code == 404


def test_a_stranger_cannot_run_in_someone_elses_course(stage, database):
    other = attempt_setup()

    resp = run(signed_in(other.student), stage, "SELECT 1")

    assert resp.status_code == 404


def test_the_run_form_is_post_only(stage, database):
    assert get(database, url(stage, "/run")).status_code == 405


def test_the_course_page_leads_to_the_sandbox(stage):
    html = get(signed_in(stage.student), f"/my/courses/{stage.offering.uuid}").content.decode()

    assert f'action="{url(stage)}"' in html and "Песочница SQL" in html
