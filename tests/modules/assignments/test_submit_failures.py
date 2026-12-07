import time
from datetime import timedelta
from uuid import uuid4

import psycopg
import pytest
from cluster_support import clean_cluster  # noqa: F401
from django.conf import settings
from django.utils import timezone
from submit_support import accept, accepted_events, fail_times, ready_attempt, run, set_due

from modules.assignments import commands, submitting
from modules.assignments.exceptions import Conflict
from modules.assignments.models import Attempt, Submission, SubmissionArtifact
from modules.environments import commands as env_commands
from modules.environments import maintenance
from modules.environments import queries as environments
from modules.environments.models import Snapshot
from modules.operations import worker
from modules.operations.models import Operation
from shared.actor import ActorContext, Role

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("clean_cluster")]


@pytest.fixture(autouse=True)
def enabled(settings):
    settings.SUBMIT_WITH_DB_ENABLED = True


def assert_one_clean_submission(env, box):
    assert Submission.objects.count() == 1
    assert SubmissionArtifact.objects.count() == 2
    assert Snapshot.objects.filter(status="ready").count() == 1
    assert accepted_events().count() == 1
    assert environments.get(env.student, box.uuid).frozen is False


# F-SUB-08, AC-009-16: процесс умер после заморозки, до снимка
def test_a_crash_after_the_freeze_is_finished_by_the_next_delivery(monkeypatch):
    env, ref, box = ready_attempt()
    fail_times(monkeypatch, env_commands, "snapshot", 1, RuntimeError("process died"))
    op = accept(env, ref)

    assert run(op).status == "unknown"
    worker.sweep()
    done = run(op)

    assert done.status == "succeeded"
    assert_one_clean_submission(env, box)


# F-SUB-08, AC-009-16: процесс умер после снимка, до подтверждения отправки
def test_a_crash_after_the_snapshot_reuses_it_and_makes_no_duplicates(monkeypatch):
    env, ref, box = ready_attempt()
    fail_times(monkeypatch, submitting.commands, "complete_submit", 1, RuntimeError("process died"))
    op = accept(env, ref)

    assert run(op).status == "unknown"
    assert Snapshot.objects.filter(status="ready").count() == 1
    assert Submission.objects.count() == 0
    worker.sweep()
    done = run(op)

    assert done.status == "succeeded"
    assert_one_clean_submission(env, box)


# F-SUB-08, AC-009-16: процесс умер после подтверждения, до разморозки
def test_a_lost_unfreeze_after_the_commit_does_not_undo_the_submission_and_recover_thaws(monkeypatch):
    env, ref, box = ready_attempt()
    fail_times(monkeypatch, env_commands, "unfreeze", 1, psycopg.OperationalError("cluster is gone"))
    op = accept(env, ref)

    done = run(op)

    assert done.status == "succeeded"
    assert Submission.objects.count() == 1
    assert environments.get(env.student, box.uuid).frozen is True
    monkeypatch.setitem(settings.SNAPSHOTS, "hold_s", 0)
    maintenance.recover()
    assert_one_clean_submission(env, box)


# F-SUB-08, AC-009-11
def test_a_failure_after_the_due_time_keeps_the_request_on_time(monkeypatch):
    env, ref, _ = ready_attempt()
    set_due(env, timezone.now() + timedelta(seconds=3))
    fail_times(monkeypatch, env_commands, "snapshot", 1, RuntimeError("process died"))
    op = accept(env, ref)
    assert run(op).status == "unknown"
    time.sleep(3.5)
    worker.sweep()

    done = run(op)

    sub = Submission.objects.get()
    assert done.status == "succeeded"
    assert sub.is_late is False
    assert sub.accepted_at <= sub.due_at


# F-SUB-08: ключ окончательно проваленной операции не оживляет её
def test_the_key_of_a_failed_operation_cannot_start_a_new_submission(monkeypatch):
    env, ref, _ = ready_attempt()
    with monkeypatch.context() as patch:
        patch.setattr(env_commands.provisioner, "take", _broken)
        op = accept(env, ref)
        for _ in range(2):
            assert run(op).status == "unknown"
            worker.sweep()
        assert run(op).status == "failed"

    with pytest.raises(Conflict) as err:
        accept(env, ref, 1, "key-1")

    assert type(err.value) is Conflict
    assert Attempt.objects.get(uuid=ref.uuid).status == "in_progress"
    assert Operation.objects.filter(kind="assignments.submit").count() == 1
    assert run(accept(env, ref, 1, "key-2")).status == "succeeded"


def _service():
    return ActorContext(user_uuid=None, correlation_id=uuid4(), roles=(Role("service"),))


# F-SUB-08: повторная доставка операции, от которой уже отказались, не трогает среду студента
def test_a_redelivery_after_the_give_up_does_not_freeze_the_environment():
    env, ref, box = ready_attempt()
    op = accept(env, ref)
    commands.fail_submit(_service(), op.uuid, "submit_failed")

    done = run(op)

    assert (done.status, done.error_code) == ("failed", "superseded")
    assert environments.get(env.student, box.uuid).frozen is False
    assert Snapshot.objects.count() == 0
    assert Attempt.objects.get(uuid=ref.uuid).status == "in_progress"


def test_a_redelivery_of_an_old_operation_after_a_new_submission_does_not_touch_it():
    env, ref, _ = ready_attempt()
    old = accept(env, ref)
    commands.fail_submit(_service(), old.uuid, "submit_failed")
    new = accept(env, ref, 1, "key-2")

    assert run(old).error_code == "superseded"

    row = Attempt.objects.get(uuid=ref.uuid)
    assert (row.status, row.submit_operation) == ("submitting", new.uuid)
    assert run(new).status == "succeeded"


def _broken(source, snap):
    raise psycopg.OperationalError("cluster is gone")
