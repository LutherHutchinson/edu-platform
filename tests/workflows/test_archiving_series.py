"""Очистка и восстановление баз серий (WORK-M1A-030, срез 2)."""

from datetime import timedelta
from uuid import uuid4

import pytest
from cluster_support import clean_cluster, run_provision  # noqa: F401
from django.db import connection
from django.utils import timezone
from test_practice_reset import page, reset, second_attempt, send_work, series  # noqa: F401

from modules.assignments import commands as attempts
from modules.environments import queries as environments
from modules.environments.models import Environment, EnvironmentGeneration, Snapshot
from modules.environments.provisioner import provisioner
from modules.execution.models import ExecutionJob
from modules.operations import worker
from modules.operations.models import Operation
from workflows import archiving

pytestmark = pytest.mark.django_db


def idle():
    Environment.objects.update(status="ready", last_activity_at=timezone.now() - timedelta(days=15))


def env():
    return Environment.objects.get()


def latest():
    return EnvironmentGeneration.objects.order_by("number").last()


def ran(stage):
    """Запись о запуске SQL в текущем поколении, как её оставляет execution."""
    ExecutionJob.objects.create(
        generation_id=latest().uuid,
        actor_id=stage.student.user_uuid,
        sql="SELECT 1",
        idempotency_key=uuid4().hex,
        payload_hash="0" * 64,
    )


def submitted(stage):
    send_work(stage, stage.ref, "key-1")
    idle()


# AC-006-14
def test_a_series_saved_by_the_last_submission_is_dropped_and_comes_back(series):  # noqa: F811
    ran(series)
    submitted(series)
    snap, old = Snapshot.objects.get(status="ready"), latest().db_name

    archiving.archive_idle()

    assert (env().status, env().archived_from) == ("archived", snap)
    worker.execute(Operation.objects.get(kind="environments.drop").uuid)
    assert not provisioner.exists(old)

    attempts.start_attempt(series.student, series.offering.uuid, series.items[1].uuid)
    gen = latest()
    run_provision(environments.get(series.student, env().uuid), gen.number)

    assert (gen.origin, gen.restored_from, env().status) == ("snapshot", snap, "ready")
    assert provisioner.ready(gen.db_name)
    assert not environments.recreated(series.student, env().uuid)


# AC-006-15
def test_a_series_with_work_after_the_submission_is_kept(series):  # noqa: F811
    submitted(series)
    ran(series)

    archiving.archive_idle()

    assert env().status == "ready"


def test_a_series_reset_to_the_submission_and_untouched_is_dropped(series):  # noqa: F811
    submitted(series)
    item = second_attempt(series)
    reset(series, assignment=item)
    run_provision(environments.get(series.student, env().uuid), 2)
    idle()

    archiving.archive_idle()

    assert (env().status, env().archived_from) == ("archived", Snapshot.objects.get(status="ready"))


def test_a_series_reset_and_then_used_is_kept(series):  # noqa: F811
    submitted(series)
    item = second_attempt(series)
    reset(series, assignment=item)
    run_provision(environments.get(series.student, env().uuid), 2)
    ran(series)
    idle()

    archiving.archive_idle()

    assert env().status == "ready"


def test_a_snapshot_over_the_quota_does_not_stand_for_the_database(series, settings):  # noqa: F811
    submitted(series)
    settings.LEARNING_DB_QUOTA = Snapshot.objects.get(status="ready").size + 1024

    archiving.archive_idle()

    assert env().status == "ready"


def test_the_application_may_write_the_restore_source():
    with connection.cursor() as cur:
        cur.execute("SELECT has_column_privilege('edu_app', 'environments_environment', 'archived_from_id', 'UPDATE')")
        assert cur.fetchone() == (True,)
