"""Сверка и отказы проверки без кластера и runner: только PostgreSQL."""

from uuid import uuid4

import pytest
from assessment_support import published, service, submission_of
from assignment_support import attempt_setup

from modules.assessment import commands as assessment
from modules.assessment.models import AssessmentRun
from modules.operations.contracts import DONE, NOT_DONE, UNDETERMINED, OperationRef
from modules.operations.exceptions import Conflict
from modules.operations.models import Operation
from workflows import assessment as process

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def enabled(settings):
    settings.ASSESSMENT_ENABLED = True


def ref(sub, number=None):
    key = f"check:{sub.uuid}" + (f":{number}" if number else "")
    return OperationRef(uuid4(), process.KIND, key, "unknown", 1, "", "")


def second_run(sub):
    first = assessment.start_run(service(), sub.uuid)
    assessment.record_failure(service(), first.uuid, "runner_unavailable")
    version = AssessmentRun.objects.get(uuid=first.uuid).criteria_version
    return AssessmentRun.objects.create(submission=sub.uuid, number=2, criteria_version=version)


def test_a_check_without_criteria_waits_for_them_quietly():
    env = attempt_setup()
    sub = submission_of(env)

    assert process.reconcile(ref(sub)).state == UNDETERMINED

    published(env)
    assert process.reconcile(ref(sub)).state == NOT_DONE


def test_an_old_operation_leaves_a_newer_run_alone():
    env = attempt_setup()
    published(env)
    sub = submission_of(env)
    newer = second_run(sub)

    old = process.reconcile(ref(sub))

    assert (old.state, old.result_ref) == (DONE, "superseded")
    assert process.run(ref(sub)) == "superseded"
    assert process.reconcile(ref(sub, 2)).state == NOT_DONE
    newer.refresh_from_db()
    assert newer.status == "queued"


def test_a_restart_of_the_first_run_joins_the_operation_of_the_submission():
    env = attempt_setup()
    sub = submission_of(env)

    process.on_accepted(uuid4(), {"submission": str(sub.uuid)})
    process.on_restart(uuid4(), {"submission": str(sub.uuid), "number": 1})

    keys = Operation.objects.filter(kind=process.KIND).values_list("idempotency_key", flat=True)
    assert list(keys) == [f"check:{sub.uuid}"]


# перехваченная операция не должна записать сбой запуску, который ведёт новая попытка
def test_a_lost_operation_does_not_fail_the_run(monkeypatch):
    env = attempt_setup()
    published(env)
    sub = submission_of(env, snapshot=uuid4())
    monkeypatch.setattr(process, "pause", lambda seconds: None)
    monkeypatch.setattr(process, "_check", lambda svc, owner, run, attempt, snapshot, beat: process._tick(beat, 0))

    def lost():
        raise Conflict("operation is not in the expected state")

    with pytest.raises(process.Superseded):
        process.run(ref(sub), attempt=process.ATTEMPTS, beat=lost)

    assert AssessmentRun.objects.get(submission=sub.uuid).status != "technical_failure"


@pytest.mark.parametrize(
    ("error", "attempt", "snapshot"),
    [
        (process.CopyFailed, 1, True),
        (OSError, process.ATTEMPTS, True),
        (OSError, process.MAX_DELIVERIES + 1, True),
        (OSError, 1, False),
    ],
)
def test_a_lost_operation_records_no_failure_before_the_next_heartbeat(monkeypatch, error, attempt, snapshot):
    env = attempt_setup()
    published(env)
    sub = submission_of(env, snapshot=uuid4() if snapshot else None)

    def broken(*_):
        raise error

    monkeypatch.setattr(process, "_check", broken)

    def lost():
        raise Conflict("operation is not in the expected state")

    with pytest.raises(process.Superseded):
        process.run(ref(sub), attempt=attempt, beat=lost)

    assert AssessmentRun.objects.get(submission=sub.uuid).status != "technical_failure"


def test_a_live_operation_still_records_the_failure(monkeypatch):
    env = attempt_setup()
    published(env)
    sub = submission_of(env, snapshot=uuid4())

    def broken(*_):
        raise process.CopyFailed

    monkeypatch.setattr(process, "_check", broken)

    process.run(ref(sub), beat=lambda: None)

    assert AssessmentRun.objects.get(submission=sub.uuid).failure_kind == "copy_unavailable"
