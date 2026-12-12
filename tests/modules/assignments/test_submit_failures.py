import time
from datetime import timedelta
from uuid import uuid4

import psycopg
import pytest
from cluster_support import clean_cluster, db_of  # noqa: F401
from django.db import connection, transaction
from django.utils import timezone
from psycopg import sql
from submit_support import accept, accepted_events, fail_times, ready_attempt, run, set_due, student_sql

from modules.assignments import commands, submitting
from modules.assignments.contracts import SUBMIT_ATTEMPTS
from modules.assignments.exceptions import Conflict, NotFound
from modules.assignments.models import Attempt, Submission, SubmissionArtifact
from modules.environments import commands as env_commands
from modules.environments import queries as environments
from modules.environments import snapshots
from modules.environments.exceptions import Unavailable
from modules.environments.models import Environment, Snapshot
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


@pytest.mark.parametrize("recover", ["resubmit", "unfreeze"])
def test_edu_app_recovers_an_interrupted_snapshot_transfer(recover):
    env, ref, box = ready_attempt()
    source = db_of(box)
    holder = f"snap_{uuid4().hex[:16]}"
    prov = env_commands.provisioner
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET LOCAL ROLE edu_app")
        cursor.execute("SELECT current_user")
        assert cursor.fetchone() == ("edu_app",)
        op = accept(env, ref)
        env_commands.freeze(env.student, box.uuid, box.generation, op.uuid)
        frozen = f"{source}_frz"
        leftover = Snapshot.objects.create(
            environment=Environment.objects.get(uuid=box.uuid), token=op.uuid, generation=box.generation, db_name=holder
        )
        with prov.control() as conn:
            prov._create_holder(conn, holder)
            prov._copy(conn, frozen, holder)
        prov._reassign(holder, source, holder)

        # живую копию не трогаем, пока не истекли таймауты её шагов
        Snapshot.objects.filter(pk=leftover.pk).update(updated_at=timezone.now() - timedelta(hours=1))
        if recover == "unfreeze":
            # Сбой после возврата владельца, но до выдачи CONNECT
            prov._return_database(frozen, source)
            with prov.control() as conn:
                query = sql.SQL("REVOKE CONNECT ON DATABASE {} FROM {}")
                conn.execute(query.format(sql.Identifier(frozen), sql.Identifier(source)))

        with prov.control() as conn:
            row = conn.execute(
                "SELECT pg_get_userbyid(datdba), has_database_privilege(%s, oid, 'CONNECT') "
                "FROM pg_database WHERE datname = %s",
                [source, frozen],
            ).fetchone()
        assert row == (source if recover == "unfreeze" else holder, False)

        if recover == "resubmit":
            with snapshots._copy_lock(leftover.environment):
                assert run(op).status == "unknown"
                leftover.refresh_from_db()
                assert leftover.status == "preparing" and prov.exists(holder)
            worker.sweep()
            assert run(op).status == "succeeded"
            assert_one_clean_submission(env, box)
        else:
            commands.fail_submit(_service(), op.uuid, "submit_failed")
            env_commands.unfreeze(env.student, box.uuid, op.uuid)
            assert not Submission.objects.exists()

        leftover.refresh_from_db()
        assert leftover.status == "abandoned"
        with prov.control() as conn:
            assert conn.execute(
                "SELECT pg_get_userbyid(datdba), has_database_privilege(%s, oid, 'CONNECT') "
                "FROM pg_database WHERE datname = %s",
                [source, source],
            ).fetchone() == (source, True)
            assert conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", [holder]).fetchone() is None
            assert conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", [holder]).fetchone() is None
        assert student_sql(source, "SELECT name FROM field") == [("one",)]
        cursor.execute("RESET ROLE")


def test_edu_app_accepts_and_finalizes_a_submission():
    env, ref, box = ready_attempt()
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET LOCAL ROLE edu_app")
        cursor.execute("SELECT current_user")
        assert cursor.fetchone() == ("edu_app",)
        op = accept(env, ref)
        done = run(op)
        cursor.execute("RESET ROLE")

    row = Attempt.objects.get(uuid=ref.uuid)
    assert row.submit_operation == op.uuid
    assert row.submit_terms == {"late": False}
    assert done.status == "succeeded"
    assert_one_clean_submission(env, box)


# F-SUB-08, AC-009-16: процесс умер после подтверждения, до разморозки
def test_reconcile_unfreezes_after_a_crash_after_submitting(monkeypatch):
    env, ref, box = ready_attempt()
    op = accept(env, ref)
    lost = BaseException("worker stopped")
    fail_times(monkeypatch, env_commands, "unfreeze", 1, lost)

    with pytest.raises(BaseException, match="worker stopped"):
        run(op)
    assert Submission.objects.count() == 1
    assert environments.get(env.student, box.uuid).frozen is True
    assert worker.expire(op.uuid, 1, timezone.now())

    worker.sweep()

    done = Operation.objects.get(uuid=op.uuid)
    assert done.status == "succeeded"
    assert done.attempts == 1
    assert_one_clean_submission(env, box)


def test_lost_unfreeze_is_retried_without_repeating_the_submission(monkeypatch):
    env, ref, box = ready_attempt()
    fail_times(monkeypatch, env_commands, "unfreeze", 2, psycopg.OperationalError("cluster is gone"))
    op = accept(env, ref)

    assert run(op).status == "unknown"
    assert Submission.objects.count() == 1
    assert environments.get(env.student, box.uuid).frozen is True

    worker.sweep()

    assert Operation.objects.get(uuid=op.uuid).status == "unknown"
    assert environments.get(env.student, box.uuid).frozen is True

    worker.sweep()

    done = Operation.objects.get(uuid=op.uuid)
    assert done.status == "succeeded"
    assert done.attempts == 1
    assert_one_clean_submission(env, box)


class WorkerStopped(BaseException):
    pass


@pytest.mark.parametrize("crash", [False, True], ids=["unfreeze-error", "worker-stopped"])
def test_failed_submission_unfreezes_under_edu_app(monkeypatch, crash):
    env, ref, box = ready_attempt()
    fail_times(monkeypatch, env_commands, "snapshot", 3, psycopg.OperationalError("snapshot unavailable"))
    err = WorkerStopped("worker stopped") if crash else psycopg.OperationalError("unfreeze unavailable")
    fail_times(monkeypatch, env_commands, "unfreeze", 1 if crash else 2, err)
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET LOCAL ROLE edu_app")
        cursor.execute("SELECT current_user")
        assert cursor.fetchone() == ("edu_app",)
        op = accept(env, ref)

        for _ in range(2):
            assert run(op).status == "unknown"
            worker.sweep()

        if crash:
            with pytest.raises(WorkerStopped):
                run(op)
            assert worker.expire(op.uuid, 3, timezone.now() + timedelta(seconds=1))
        else:
            assert run(op).status == "unknown"

        assert Attempt.objects.get(uuid=ref.uuid).status == "in_progress"
        assert environments.get(env.student, box.uuid).frozen is True
        worker.sweep()

        if not crash:
            assert run(op).status == "unknown"
            assert environments.get(env.student, box.uuid).frozen is True
            worker.sweep()

        done = run(op)
        assert (done.status, done.error_code) == ("failed", "superseded")
        assert environments.get(env.student, box.uuid).frozen is False
        assert not Snapshot.objects.exists()
        assert not Submission.objects.exists()
        assert not accepted_events().exists()
        cursor.execute("RESET ROLE")


def test_a_new_submission_cannot_leave_the_previous_freeze_behind(monkeypatch):
    env, ref, box = ready_attempt()
    fail_times(monkeypatch, env_commands, "snapshot", 3, psycopg.OperationalError("snapshot unavailable"))
    fail_times(monkeypatch, env_commands, "unfreeze", 2, Unavailable("unfreeze unavailable"))
    old = accept(env, ref)

    for _ in range(2):
        assert run(old).status == "unknown"
        worker.sweep()
    assert run(old).status == "unknown"

    with pytest.raises(Conflict, match="previous submission environment is still frozen"):
        accept(env, ref, key="key-2")
    assert Attempt.objects.get(uuid=ref.uuid).submit_operation == old.uuid
    assert Operation.objects.filter(kind="assignments.submit").count() == 1
    assert environments.get(env.student, box.uuid).frozen is True

    new = accept(env, ref, key="key-2")

    assert environments.get(env.student, box.uuid).frozen is False
    assert run(new).status == "succeeded"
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


def _fail_in_turn(monkeypatch, errors):
    real = env_commands.unfreeze
    queue = list(errors)

    def wrapper(*args, **kwargs):
        if queue:
            raise queue.pop(0)
        return real(*args, **kwargs)

    monkeypatch.setattr(env_commands, "unfreeze", wrapper)


def test_a_vanished_environment_does_not_stop_the_submission_from_finishing(monkeypatch):
    env, ref, box = ready_attempt()
    op = accept(env, ref)
    fail_times(monkeypatch, env_commands, "unfreeze", 1, NotFound("environment is gone"))

    assert run(op).status == "succeeded"
    assert Submission.objects.count() == 1


def test_reconcile_finishes_when_the_environment_vanished_after_the_submission(monkeypatch):
    env, ref, box = ready_attempt()
    op = accept(env, ref)
    _fail_in_turn(monkeypatch, [psycopg.OperationalError("cluster is gone"), NotFound("environment is gone")])

    assert run(op).status == "unknown"
    worker.sweep()

    assert Operation.objects.get(uuid=op.uuid).status == "succeeded"
    assert Submission.objects.count() == 1


def test_a_new_request_is_accepted_when_the_old_environment_vanished(monkeypatch):
    env, ref, _ = ready_attempt()
    old = accept(env, ref)
    commands.fail_submit(_service(), old.uuid, "submit_failed")
    fail_times(monkeypatch, env_commands, "unfreeze", 1, NotFound("environment is gone"))

    new = accept(env, ref, 1, "key-2")

    assert Attempt.objects.get(uuid=ref.uuid).submit_operation == new.uuid


def test_the_old_freeze_is_released_outside_the_attempt_transaction(monkeypatch):
    env, ref, _ = ready_attempt()
    old = accept(env, ref)
    commands.fail_submit(_service(), old.uuid, "submit_failed")
    real = env_commands.unfreeze
    seen = []

    def spy(*args, **kwargs):
        # внутри atomic у принятия запроса был бы savepoint
        seen.append(bool(connection.savepoint_ids))
        return real(*args, **kwargs)

    monkeypatch.setattr(env_commands, "unfreeze", spy)
    accept(env, ref, 1, "key-2")

    assert seen == [False]


def test_a_busy_copy_lock_does_not_use_up_submit_attempts():
    env, ref, box = ready_attempt()
    op = accept(env, ref)
    row = Environment.objects.get(uuid=box.uuid)

    with snapshots._copy_lock(row):
        with pytest.raises(Conflict):
            submitting.run(op, attempt=SUBMIT_ATTEMPTS)

    assert Attempt.objects.get(uuid=ref.uuid).status == "submitting"
    assert submitting.run(op, attempt=1)


def test_a_fresh_unfinished_copy_is_not_abandoned_by_a_retry():
    env, ref, box = ready_attempt()
    op = accept(env, ref)
    env_commands.freeze(env.student, box.uuid, box.generation, op.uuid)
    leftover = Snapshot.objects.create(
        environment=Environment.objects.get(uuid=box.uuid),
        token=op.uuid,
        generation=box.generation,
        db_name=f"snap_{uuid4().hex[:16]}",
    )

    assert run(op).status == "unknown"
    leftover.refresh_from_db()
    assert leftover.status == "preparing"

    Snapshot.objects.filter(pk=leftover.pk).update(updated_at=timezone.now() - timedelta(hours=1))
    worker.sweep()

    assert run(op).status == "succeeded"
    leftover.refresh_from_db()
    assert leftover.status == "abandoned"


def test_a_failed_unfreeze_keeps_the_abandonment_of_the_copy(monkeypatch):
    env, ref, box = ready_attempt()
    op = accept(env, ref)
    env_commands.freeze(env.student, box.uuid, box.generation, op.uuid)
    leftover = Snapshot.objects.create(
        environment=Environment.objects.get(uuid=box.uuid),
        token=op.uuid,
        generation=box.generation,
        db_name=f"snap_{uuid4().hex[:16]}",
    )
    Snapshot.objects.filter(pk=leftover.pk).update(updated_at=timezone.now() - timedelta(hours=1))
    prov = env_commands.provisioner
    monkeypatch.setattr(prov, "has_source_access", lambda name: False)
    monkeypatch.setattr(prov, "unfreeze", _broken_unfreeze)

    with pytest.raises(Unavailable):
        env_commands.unfreeze(env.student, box.uuid, op.uuid)

    leftover.refresh_from_db()
    assert leftover.status == "abandoned"


def test_a_cluster_error_while_abandoning_is_reported_as_unavailable(monkeypatch):
    env, ref, box = ready_attempt()
    op = accept(env, ref)
    env_commands.freeze(env.student, box.uuid, box.generation, op.uuid)
    leftover = Snapshot.objects.create(
        environment=Environment.objects.get(uuid=box.uuid),
        token=op.uuid,
        generation=box.generation,
        db_name=f"snap_{uuid4().hex[:16]}",
    )
    Snapshot.objects.filter(pk=leftover.pk).update(updated_at=timezone.now() - timedelta(hours=1))
    monkeypatch.setattr(env_commands.provisioner, "drop", _broken_drop)

    with pytest.raises(Unavailable):
        env_commands.snapshot(env.student, box.uuid, op.uuid)


def _broken_unfreeze(name):
    raise psycopg.OperationalError("cluster is gone")


def _broken_drop(name):
    raise psycopg.OperationalError("cluster is gone")


def test_a_resubmission_from_the_form_releases_the_old_freeze_outside_the_transaction(monkeypatch):
    env, ref, box = ready_attempt()
    old = accept(env, ref)
    env_commands.freeze(env.student, box.uuid, box.generation, old.uuid)
    commands.fail_submit(_service(), old.uuid, "submit_failed")
    prov = env_commands.provisioner
    real = prov.unfreeze
    seen = []

    def spy(name):
        seen.append(len(connection.savepoint_ids))
        return real(name)

    monkeypatch.setattr(prov, "unfreeze", spy)
    new = commands.submit_answer(env.student, ref.uuid, "main", "SELECT 2", 1, "key-2")

    # один savepoint это транзакция самой разморозки, блокировки попытки над ней нет
    assert seen == [1]
    assert Attempt.objects.get(uuid=ref.uuid).submit_operation == new.uuid
