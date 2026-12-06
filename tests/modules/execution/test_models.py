"""Модели и права execution (WORK-M1A-013, срез 1)."""

from uuid import uuid4

import pytest
from django.db import IntegrityError, connection, transaction
from env_support import make_template, offering, student
from modules.execution.models import ExecutionAttempt, ExecutionJob, ExecutionResult, SQLSession

from modules.environments import commands
from modules.environments.contracts import SANDBOX
from modules.environments.models import EnvironmentGeneration

pytestmark = pytest.mark.django_db


def make_job(user=None, key="k1", **over):
    if user is None:
        user, a = student()
        commands.ensure(a, user.uuid, offering(), SANDBOX, None, make_template().uuid)
    gen = EnvironmentGeneration.objects.latest("id")
    fields = {"actor": user, "generation": gen, "sql": "SELECT 1", "idempotency_key": key, "payload_hash": "h" * 64}
    return ExecutionJob.objects.create(**{**fields, **over})


def test_job_starts_accepted_and_interactive():
    job = make_job()

    assert (job.status, job.purpose) == ("accepted", "interactive")
    assert job.uuid and job.created_at


def test_one_key_per_actor():
    job = make_job()

    with pytest.raises(IntegrityError), transaction.atomic():
        make_job(user=job.actor)
    other = make_job(user=None, key="k1")
    assert other.pk != job.pk


@pytest.mark.parametrize("field,value", [("status", "weird"), ("purpose", "other")])
def test_unknown_status_and_purpose_are_refused(field, value):
    with pytest.raises(IntegrityError):
        make_job(**{field: value})


def test_attempt_numbers_are_unique_per_job_and_result_is_single():
    job = make_job()
    ExecutionAttempt.objects.create(job=job, number=1)
    ExecutionResult.objects.create(job=job, columns=[], row_count=0, truncated=False, preview=[])

    with pytest.raises(IntegrityError), transaction.atomic():
        ExecutionAttempt.objects.create(job=job, number=1)
    with pytest.raises(IntegrityError), transaction.atomic():
        ExecutionResult.objects.create(job=job, columns=[], row_count=0, truncated=False, preview=[])


def test_session_has_status_and_generation():
    user, a = student()
    commands.ensure(a, user.uuid, offering(), SANDBOX, None, make_template().uuid)
    gen = EnvironmentGeneration.objects.latest("id")

    session = SQLSession.objects.create(actor=user, generation=gen)

    assert session.status == "open"
    with pytest.raises(IntegrityError), transaction.atomic():
        SQLSession.objects.create(actor=user, generation=gen, status="weird")


def test_app_role_cannot_delete_or_rewrite_history():
    job = make_job()
    ExecutionAttempt.objects.create(job=job, number=1)
    ExecutionResult.objects.create(job=job, columns=[], row_count=0, truncated=False, preview=[])
    session = SQLSession.objects.create(actor=job.actor, generation=job.generation)
    denied = [
        "DELETE FROM execution_executionjob",
        "DELETE FROM execution_executionattempt",
        "DELETE FROM execution_executionresult",
        "DELETE FROM execution_sqlsession",
        "UPDATE execution_executionjob SET sql = 'x'",
        "UPDATE execution_executionjob SET idempotency_key = 'x'",
        "UPDATE execution_executionresult SET preview = '[]'",
        "UPDATE execution_sqlsession SET generation_id = generation_id",
    ]
    for query in denied:
        with connection.cursor() as cur, transaction.atomic():
            cur.execute("SET LOCAL ROLE edu_app")
            with pytest.raises(Exception, match="permission denied"):
                cur.execute(query)
    assert session.pk


def test_app_role_updates_only_the_state_columns():
    job = make_job()
    session = SQLSession.objects.create(actor=job.actor, generation=job.generation)

    with connection.cursor() as cur:
        cur.execute("SET LOCAL ROLE edu_app")
        cur.execute("UPDATE execution_executionjob SET status = 'running', updated_at = now()")
        cur.execute("UPDATE execution_sqlsession SET status = 'closed', updated_at = now()")
        cur.execute("UPDATE execution_executionattempt SET finished_at = now()")
    assert ExecutionJob.objects.get(pk=job.pk).status == "running"
    assert SQLSession.objects.get(pk=session.pk).status == "closed"
    assert uuid4()
