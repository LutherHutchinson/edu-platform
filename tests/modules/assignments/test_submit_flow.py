import json
import threading
import time
from datetime import timedelta
from pathlib import Path

import psycopg
import pytest
from cluster_support import clean_cluster, connect_as, db_of  # noqa: F401
from course_support import ADMIN
from django.db import connection
from django.utils import timezone
from submit_support import (
    accept,
    accepted_events,
    copy_of_snapshot,
    ready_attempt,
    run,
    set_due,
    student_sql,
)

from modules.assignments import commands, submitting
from modules.assignments.models import Attempt, Submission
from modules.audit import queries as audit
from modules.audit.contracts import ObjectRef
from modules.courses import queries as course_queries
from modules.environments import commands as env_commands
from modules.environments import queries as environments
from modules.environments.copying import CopyRefused
from modules.environments.models import Snapshot
from modules.operations import worker
from modules.operations.contracts import MAX_DELIVERIES
from modules.operations.models import Operation

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("clean_cluster")]

SCHEMA = Path(__file__).parents[3] / "docs/02-architecture/contracts/schemas/submission-accepted.schema.json"


@pytest.fixture(autouse=True)
def enabled(settings):
    settings.SUBMIT_WITH_DB_ENABLED = True


# F-SUB-01, AC-009-01, 03
def test_submission_holds_the_code_and_the_snapshot_and_publishes_one_event():
    env, ref, box = ready_attempt()
    student_sql(db_of(box), "CREATE TABLE mark (n int)", "INSERT INTO mark VALUES (1)")
    op = accept(env, ref)

    done = run(op)

    sub = Submission.objects.get(attempt__uuid=ref.uuid)
    row = Attempt.objects.get(uuid=ref.uuid)
    assert (done.status, done.error_code, done.result_ref) == ("succeeded", "", str(sub.uuid))
    assert (row.status, sub.accepted_at) == ("submitted", row.submit_accepted_at)
    assert (sub.engine, sub.engine_version, sub.is_late) == ("postgresql", "18", False)
    arts = {a.kind: a.manifest_entry for a in sub.artifacts.all()}
    assert set(arts) == {"code", "db_snapshot"}
    assert arts["code"]["slots"] == {"main": "SELECT 1"}
    snap = Snapshot.objects.get(status="ready")
    assert arts["db_snapshot"]["snapshot"] == str(snap.uuid)
    assert environments.get(env.student, box.uuid).frozen is False
    actions = [e.action for e in audit.events_for(ADMIN, ObjectRef("attempt", ref.uuid))]
    assert "submission.accepted" in actions


def test_event_payload_matches_the_published_schema():
    env, ref, _ = ready_attempt()
    run(accept(env, ref))

    sub = Submission.objects.get(attempt__uuid=ref.uuid)
    msg = accepted_events().get()
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    envelope = {"event_id", "type"}
    assert set(schema["required"]) - envelope <= set(msg.payload)
    assert set(msg.payload) <= set(schema["properties"]) - envelope
    enrollment = course_queries.enrollment_of(env.student, env.student.user_uuid, env.offering.uuid)
    assert msg.payload["submission"] == str(sub.uuid)
    assert msg.payload["assignment"] == str(env.assignment.uuid)
    assert msg.payload["enrollment"] == str(enrollment)


# F-SUB-07, AC-009-12
def test_student_changes_after_the_submission_do_not_touch_the_fixed_state():
    env, ref, box = ready_attempt()
    student_sql(db_of(box), "CREATE TABLE mark (n int)", "INSERT INTO mark VALUES (1)")
    run(accept(env, ref))

    student_sql(db_of(box), "UPDATE mark SET n = 100", "INSERT INTO mark VALUES (2)")

    assert student_sql(copy_of_snapshot(env), "SELECT n FROM mark ORDER BY n") == [(1,)]


# F-SUB-07, AC-009-09
def test_three_failed_deliveries_leave_no_submission_and_an_open_attempt_and_environment(monkeypatch):
    env, ref, box = ready_attempt()

    def broken(source, snap):
        raise psycopg.OperationalError("cluster is gone")

    monkeypatch.setattr(env_commands.provisioner, "take", broken)
    op = accept(env, ref)

    for _ in range(2):
        assert run(op).status == "unknown"
        worker.sweep()
    done = run(op)

    row = Attempt.objects.get(uuid=ref.uuid)
    assert (done.status, done.error_code) == ("failed", "submit_failed")
    assert (row.status, row.submit_key, row.submit_operation) == ("in_progress", "", op.uuid)
    assert row.submit_accepted_at is not None
    assert Submission.objects.count() == 0 and accepted_events().count() == 0
    assert environments.get(env.student, box.uuid).frozen is False
    actions = [e.action for e in audit.events_for(ADMIN, ObjectRef("attempt", ref.uuid))]
    assert actions[-1] == "submission.failed"
    assert student_sql(db_of(box), "SELECT count(*) FROM field") == [(1,)]


def test_a_database_that_does_not_fit_fails_at_once_without_retries(monkeypatch):
    env, ref, box = ready_attempt()

    def refused(source, snap):
        raise CopyRefused("too big")

    monkeypatch.setattr(env_commands.provisioner, "take", refused)
    op = accept(env, ref)

    done = run(op)

    assert (done.status, done.error_code) == ("failed", "snapshot_refused")
    assert Attempt.objects.get(uuid=ref.uuid).status == "in_progress"
    assert environments.get(env.student, box.uuid).frozen is False


# F-SUB-07, AC-009-10
def test_a_request_accepted_before_the_due_time_is_on_time_even_if_the_snapshot_is_done_after_it():
    env, ref, _ = ready_attempt()
    set_due(env, timezone.now() + timedelta(seconds=3))
    op = accept(env, ref)
    time.sleep(3.5)

    run(op)

    sub = Submission.objects.get(attempt__uuid=ref.uuid)
    assert sub.is_late is False
    assert sub.due_at is not None and sub.accepted_at <= sub.due_at < timezone.now()


# F-SUB-04, AC-009-17
def test_a_late_request_under_a_penalty_policy_records_the_lateness_and_the_policy():
    env, ref, _ = ready_attempt()
    set_due(env, timezone.now() - timedelta(hours=2))
    policy = commands.set_late_policy(
        env.teacher,
        env.offering.uuid,
        env.assignment.uuid,
        "deduction",
        {"percent_per_day": 10, "max_penalty": 50},
        None,
    )

    run(accept(env, ref))

    sub = Submission.objects.get(attempt__uuid=ref.uuid)
    assert sub.is_late is True
    assert sub.late_policy.uuid == policy.uuid
    assert sub.due_at is not None and sub.deadline is not None


# F-SUB-06, AC-009-15
def test_a_write_during_the_submission_is_either_in_the_snapshot_or_rejected():
    env, ref, box = ready_attempt()
    db = db_of(box)
    student_sql(db, "CREATE TABLE log (id int PRIMARY KEY)")
    attempted, acked, state = [], [], {"stopped_by_freeze": False}
    stop = threading.Event()

    def writer():
        i = 0
        while not stop.is_set():
            i += 1
            attempted.append(i)
            try:
                with connect_as(db, autocommit=True) as conn:
                    conn.execute("INSERT INTO log VALUES (%s)", [i])
                acked.append(i)
            except psycopg.Error:
                state["stopped_by_freeze"] = True
                break
        # connect_as ходит в ORM, без close поток оставит сессию в test-БД
        connection.close()

    thread = threading.Thread(target=writer, daemon=True)
    thread.start()
    time.sleep(0.5)
    done = run(accept(env, ref))
    stop.set()
    thread.join(20)

    rows = {r[0] for r in student_sql(copy_of_snapshot(env), "SELECT id FROM log")}
    assert done.status == "succeeded"
    assert state["stopped_by_freeze"], "the writer was not stopped by the freeze"
    assert set(acked) <= rows <= set(attempted)


# F-SUB-08, AC-009-16
def test_a_redelivery_after_success_makes_no_second_submission_or_event():
    env, ref, _ = ready_attempt()
    op = accept(env, ref)
    done = run(op)

    again = submitting.run(Operation.objects.get(uuid=op.uuid).to_ref(), 2)

    assert again == done.result_ref
    assert Submission.objects.count() == 1
    assert accepted_events().count() == 1
    assert Snapshot.objects.filter(status="ready").count() == 1


def test_reconcile_finds_the_submission_of_an_operation_that_lost_its_mark():
    env, ref, _ = ready_attempt()
    op = accept(env, ref)
    run(op)
    Operation.objects.filter(uuid=op.uuid).update(status="unknown", result_ref="")

    worker.sweep()

    done = Operation.objects.get(uuid=op.uuid)
    assert (done.status, done.result_ref) == ("succeeded", str(Submission.objects.get().uuid))


# воркер гибнет каждый раз: до обработки исключения дело не доходит, счёт идёт по захватам
def test_a_submission_that_keeps_killing_the_worker_reopens_the_attempt_without_new_work(monkeypatch):
    env, ref, box = ready_attempt()
    op = accept(env, ref)
    env_commands.freeze(env.student, box.uuid, box.generation, op.uuid)
    Operation.objects.filter(uuid=op.uuid).update(attempts=MAX_DELIVERIES)
    monkeypatch.setattr(env_commands.provisioner, "take", lambda *a: pytest.fail("no more copies"))

    done = run(op)

    row = Attempt.objects.get(uuid=ref.uuid)
    assert (done.status, done.error_code, row.status) == ("failed", "submit_failed", "in_progress")
    assert environments.get(env.student, box.uuid).frozen is False


def test_the_last_allowed_delivery_still_submits():
    env, ref, box = ready_attempt()
    op = accept(env, ref)
    Operation.objects.filter(uuid=op.uuid).update(attempts=MAX_DELIVERIES - 1)

    assert run(op).status == "succeeded"
