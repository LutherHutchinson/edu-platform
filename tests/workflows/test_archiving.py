"""Фоновая очистка и страница практики после неё (WORK-M1A-030, срез 1)."""

from datetime import timedelta
from uuid import uuid4

import psycopg
import pytest
from assignment_support import attempt_setup, new_assignment, open_assignment, publish
from cluster_support import clean_cluster, make_ready, run_provision  # noqa: F401
from django.conf import settings
from django.utils import timezone
from web import get, post, signed_in

from modules.assignments import commands as attempts
from modules.assignments.models import Attempt
from modules.environments import commands as env_commands
from modules.environments.contracts import READY
from modules.environments.models import Environment, EnvironmentGeneration
from modules.environments.provisioner import provisioner, role_password
from modules.operations import worker
from modules.operations.models import Operation
from shared.actor import ActorContext, Role
from workflows import archiving, tasks

pytestmark = pytest.mark.django_db

SERVICE = ActorContext(user_uuid=None, correlation_id=uuid4(), roles=(Role("service"),))


def started(series=None):
    stage = attempt_setup()
    if series:
        group = attempts.create_series(stage.author, stage.course.uuid, "Серия")
        stage.assignment = new_assignment(stage.author, stage.course, series=group.uuid, position=1)
        publish(stage.author, stage.assignment)
        open_assignment(stage.teacher, stage.offering, stage.assignment)
    attempts.start_attempt(stage.student, stage.offering.uuid, stage.assignment.uuid)
    Environment.objects.update(status=READY, last_activity_at=timezone.now() - timedelta(days=15))
    return stage


def url(stage, tail=""):
    return f"/my/courses/{stage.offering.uuid}/practices/{stage.assignment.uuid}{tail}"


def status():
    return Environment.objects.get().status


def test_the_job_archives_a_single_database():
    started()

    archiving.archive_idle()

    assert status() == "archived"


# AC-006-15
def test_the_job_keeps_a_series_database():
    started(series=True)

    archiving.archive_idle()

    assert status() == "ready"


def test_the_job_keeps_a_database_that_is_being_submitted():
    started()
    Attempt.objects.update(status="submitting")

    archiving.archive_idle()

    assert status() == "ready"


def test_the_job_is_scheduled():
    entry = settings.CELERY_BEAT_SCHEDULE["environments-archive"]

    assert entry["task"] == tasks.archive_environments.name == "environments.archive_idle"


# AC-006-13
def test_opening_the_page_recreates_the_database_and_says_so():
    stage = started()
    client = signed_in(stage.student)
    attempts.save_answer(stage.student, Attempt.objects.get().uuid, "sql", "SELECT 1", None)
    archiving.archive_idle()

    html = get(client, url(stage)).content.decode()

    assert EnvironmentGeneration.objects.count() == 2
    assert "Пока вы не работали с базой, она была удалена и создана заново" in html
    Environment.objects.update(status=READY)
    assert "SELECT 1" in get(client, url(stage)).content.decode()


def test_a_recently_used_database_is_not_recreated():
    stage = started()
    client = signed_in(stage.student)
    get(client, url(stage))

    archiving.archive_idle()
    html = get(client, url(stage)).content.decode()

    assert EnvironmentGeneration.objects.count() == 1
    assert "создана заново" not in html


def test_a_page_left_open_over_the_cleanup_does_not_submit_an_empty_database(settings):
    settings.SUBMIT_WITH_DB_ENABLED = True
    stage = started()
    settings.ASSESSMENT_ENABLED = True
    client = signed_in(stage.student)
    attempt = Attempt.objects.get()
    archiving.archive_idle()

    data = {"attempt": attempt.uuid, "sql": "SELECT 1", "revision": "", "submit_key": str(uuid4())}
    res = post(client, url(stage, "/submit"), data)

    assert "Состояние попытки изменилось" in res.content.decode()
    assert Attempt.objects.get().status == "in_progress"


def sql(db, query):
    cfg = settings.LEARNING_DB
    with psycopg.connect(
        dbname=db, user=db, password=role_password(db), host=cfg["HOST"], port=cfg["PORT"], autocommit=True
    ) as conn:
        cur = conn.execute(query)
        return cur.fetchall() if cur.description else []


# AC-006-13
def test_the_real_database_is_dropped_and_built_again(clean_cluster):  # noqa: F811
    _, who, ref = make_ready()
    old = EnvironmentGeneration.objects.get().db_name
    sql(old, "INSERT INTO field VALUES (2, 'two')")
    Environment.objects.update(last_activity_at=timezone.now() - timedelta(days=15))

    env_commands.archive_idle(SERVICE, ref.uuid, Environment.objects.get().version)
    worker.execute(Operation.objects.get(kind="environments.drop").uuid)
    assert not provisioner.exists(old)

    run_provision(env_commands.resume(who, ref.uuid), 2)

    new = EnvironmentGeneration.objects.get(number=2).db_name
    assert new != old and sql(new, "SELECT id FROM field") == [(1,)]
