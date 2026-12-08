"""Запуски проверочных запросов службой: назначение assessment только над средой kind check (WORK-M1A-003, срез 4б)."""

from dataclasses import replace
from uuid import uuid4

import pytest

from modules.audit.models import AuditEvent
from modules.environments.exceptions import NotFound as EnvNotFound
from modules.environments.models import Environment, Workspace
from modules.execution import commands, queries
from modules.execution.exceptions import IdempotencyMismatch, NotFound, ValidationError
from modules.execution.models import ExecutionJob
from shared.actor import Role

pytestmark = pytest.mark.django_db


def as_check(env):
    Workspace.objects.filter(environment__uuid=env.ref.uuid).update(kind="check", scope_uuid=uuid4())
    Environment.objects.filter(uuid=env.ref.uuid).update(profile="check")
    return replace(env.actor, roles=(Role("service"),))


def test_the_service_runs_a_query_over_a_check_copy_as_an_assessment_job(ready, serve):
    env = ready()
    serve()
    svc = as_check(env)

    ref = commands.run(svc, env.ref.uuid, 1, "SELECT id, s FROM t ORDER BY id", None, "check-1")

    assert (ref.status, ref.result.rows) == ("succeeded", [[1, "north"], [2, None]])
    assert ExecutionJob.objects.get(uuid=ref.uuid).purpose == "assessment"


def test_the_service_cannot_run_over_an_ordinary_environment(ready, serve):
    env = ready()
    serve()
    svc = replace(env.actor, roles=(Role("service"),))

    with pytest.raises(EnvNotFound):
        commands.run(svc, env.ref.uuid, 1, "SELECT 1", None, "check-1")

    assert not ExecutionJob.objects.exists()


def test_the_service_does_not_open_sessions_through_run(ready, serve):
    env = ready()
    serve()
    svc = as_check(env)

    with pytest.raises(ValidationError):
        commands.run(svc, env.ref.uuid, 1, "SELECT 1", uuid4(), "check-1")


# AC-010-05
def test_the_student_does_not_see_or_cancel_an_assessment_job(ready, serve):
    env = ready()
    serve()
    svc = as_check(env)
    job = commands.run(svc, env.ref.uuid, 1, "SELECT 1", None, "check-1")

    with pytest.raises(NotFound):
        queries.get(env.actor, job.uuid)
    with pytest.raises(NotFound):
        commands.cancel(env.actor, job.uuid)

    assert queries.get(svc, job.uuid).status == "succeeded"
    assert commands.cancel(svc, job.uuid).status == "succeeded"


def test_the_service_does_not_see_interactive_jobs(ready, serve):
    env = ready()
    serve()
    job = commands.run(env.actor, env.ref.uuid, 1, "SELECT 1", None, "mine-1")
    svc = as_check(env)

    with pytest.raises(NotFound):
        queries.get(svc, job.uuid)
    assert queries.get(env.actor, job.uuid).status == "succeeded"


def test_the_student_cannot_replay_an_assessment_key_to_read_its_result(ready, serve):
    env = ready()
    serve()
    svc = as_check(env)
    commands.run(svc, env.ref.uuid, 1, "SELECT 1", None, "check-1")

    with pytest.raises((IdempotencyMismatch, EnvNotFound)):
        commands.run(env.actor, env.ref.uuid, 1, "SELECT 1", None, "check-1")

    assert ExecutionJob.objects.count() == 1


def test_the_service_replays_its_own_key(ready, serve):
    env = ready()
    serve()
    svc = as_check(env)

    first = commands.run(svc, env.ref.uuid, 1, "SELECT 1", None, "check-1")
    again = commands.run(svc, env.ref.uuid, 1, "SELECT 1", None, "check-1")

    assert first.uuid == again.uuid
    assert ExecutionJob.objects.count() == 1


def test_the_query_text_of_an_assessment_job_stays_out_of_the_audit(ready, serve):
    env = ready()
    serve()
    svc = as_check(env)

    commands.run(svc, env.ref.uuid, 1, "SELECT 'hidden-marker-77'", None, "check-1")

    assert "hidden-marker-77" not in repr(list(AuditEvent.objects.values()))
