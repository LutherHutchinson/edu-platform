"""Процесс автоматической проверки на настоящем runner и кластере (WORK-M1A-003, срез 4б)."""

from decimal import Decimal
from time import sleep
from uuid import uuid4

import pytest
from assessment_support import service, submission_of
from check_support import fresh_copy
from cluster_support import clean_cluster, db_of, prov  # noqa: F401
from django.db.models.functions import Now
from submit_support import accept, accepted_events, fail_times, ready_attempt, run, student_sql

from modules.assessment import commands as assessment
from modules.assessment import queries as results
from modules.assessment.models import AssessmentRun, Grade, GradeRevision
from modules.assignments import queries as assignments
from modules.assignments.models import AssignmentVersion, Submission
from modules.audit.models import AuditEvent
from modules.environments import check_cluster
from modules.environments.models import Environment, EnvironmentGeneration, Snapshot
from modules.execution import queries as execution
from modules.execution.exceptions import NotFound
from modules.execution.models import ExecutionJob
from modules.operations import registry, worker
from modules.operations.contracts import MAX_DELIVERIES
from modules.operations.models import Operation, OutboxMessage
from workflows import assessment as process

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("clean_cluster")]

QUERY_MARK = "hidden-marker-91"
REFERENCE_MARK = "ref-marker-55"

HIDDEN = {
    "count": {
        "query": f"SELECT count(*) AS total FROM mark /* {QUERY_MARK} */",
        "expected": {"columns": ["total"], "rows": [[1]]},
    },
    "has_one": {"query": "SELECT n FROM mark WHERE n = 1", "expected": {"columns": ["n"], "rows": [[1]]}},
}


@pytest.fixture(autouse=True)
def enabled(settings, serve):
    settings.SUBMIT_WITH_DB_ENABLED = True
    settings.ASSESSMENT_ENABLED = True
    serve()
    process.register()


@pytest.fixture(autouse=True)
def provisioning(monkeypatch):
    """Ожидание готовности копии отдаёт управление воркеру провижининга, как это делает Celery."""

    def pause(seconds):
        for op in Operation.objects.filter(kind="environments.provision", status="queued"):
            worker.execute(op.uuid)
        # копию кластера проверок ждём по-настоящему
        sleep(min(seconds, 0.5))

    monkeypatch.setattr(process, "pause", pause)


def submitted(extra=(), hidden=None):
    env, ref, box = ready_attempt()
    student_sql(db_of(box), "CREATE TABLE mark (n int)", "INSERT INTO mark VALUES (1)", *extra)
    sub = Submission.objects.get(uuid=run(accept(env, ref)).result_ref)
    version = AssignmentVersion.objects.get(assignment__uuid=env.assignment.uuid).uuid
    criteria = [{"key": "count", "weight": "3", "title": "Число"}, {"key": "has_one", "weight": "7", "title": "Строка"}]
    assessment.publish_criteria(env.author, version, criteria, hidden or HIDDEN, {})
    return env, sub


def begin(sub):
    payload = {"submission": str(sub.uuid), "enrollment": str(uuid4()), "assignment": str(uuid4())}
    process.on_accepted(uuid4(), payload)
    return Operation.objects.get(kind="assessment.check", idempotency_key=f"check:{sub.uuid}")


def checked(**kw):
    env, sub = submitted(**kw)
    return env, sub, run(begin(sub))


def max_score(sub):
    return assignments.get_grading_terms(service(), sub.uuid).max_score


def copy_env(sub):
    return EnvironmentGeneration.objects.get(environment__workspace__kind="check")


def test_the_accepted_event_starts_one_check_even_when_delivered_twice(monkeypatch):
    env, sub = submitted()
    event = accepted_events().get()
    monkeypatch.setattr(registry, "_kinds", {})
    monkeypatch.setattr(registry, "_subscribers", {})
    monkeypatch.setattr(process, "_registered", False)
    process.register()

    for _ in range(2):
        worker.deliver(event.event_id, event.type, event.payload)

    assert Operation.objects.filter(kind="assessment.check").count() == 1
    assert Operation.objects.get(kind="assessment.check").idempotency_key == f"check:{sub.uuid}"


def test_nothing_starts_while_assessment_is_off(settings):
    settings.ASSESSMENT_ENABLED = False
    _, sub = submitted()

    process.on_accepted(uuid4(), {"submission": str(sub.uuid)})

    assert not Operation.objects.filter(kind="assessment.check").exists()


# AC-010-01, 02
def test_equal_behaviour_gets_the_full_score_from_the_real_runner():
    env, sub, done = checked()

    assert (done.status, done.result_ref) == ("succeeded", "completed")
    got = results.get_result(env.student, sub.uuid)
    assert got.status == "completed"
    assert [(c.key, c.passed, c.timed_out) for c in got.criteria] == [("count", True, False), ("has_one", True, False)]
    assert got.grade.final_score == max_score(sub)


def test_a_failed_criterion_costs_its_weight():
    env, sub, done = checked(extra=("INSERT INTO mark VALUES (2)",))

    got = results.get_result(env.student, sub.uuid)
    assert done.result_ref == "completed"
    assert [(c.key, c.passed) for c in got.criteria] == [("count", False), ("has_one", True)]
    assert got.grade.final_score == (max_score(sub) * Decimal("0.7")).quantize(Decimal("0.01"))


# AC-010-04
def test_an_sql_error_fails_only_its_criterion():
    hidden = HIDDEN | {"has_one": {"query": "SELECT * FROM missing_table", "expected": {"columns": ["n"], "rows": []}}}

    env, sub, done = checked(hidden=hidden)

    got = results.get_result(env.student, sub.uuid)
    assert (done.result_ref, got.status) == ("completed", "completed")
    assert [(c.key, c.passed, c.timed_out) for c in got.criteria] == [("count", True, False), ("has_one", False, False)]
    assert "missing_table" not in repr(got)


# AC-010-10
def test_a_slow_query_is_a_timeout_of_the_solution(settings):
    settings.EXECUTION = {**settings.EXECUTION, "timeout_ms": 300}
    hidden = HIDDEN | {"has_one": {"query": "SELECT pg_sleep(30)", "expected": {"columns": ["pg_sleep"], "rows": []}}}

    env, sub, done = checked(hidden=hidden)

    got = results.get_result(env.student, sub.uuid)
    assert (done.result_ref, got.status) == ("completed", "completed")
    assert [(c.key, c.passed, c.timed_out) for c in got.criteria] == [("count", True, False), ("has_one", False, True)]


def test_the_check_copy_is_closed_and_its_database_dropped_after_the_result():
    env, sub, _ = checked()
    gen = copy_env(sub)

    assert gen.environment.status == "archived"
    drop = Operation.objects.get(kind="environments.drop", idempotency_key=f"drop:{gen.uuid}")
    worker.execute(drop.uuid)
    assert not prov.exists(gen.db_name)


# AC-010-09
def test_an_unreachable_runner_is_a_technical_failure_without_a_grade(settings):
    env, sub = submitted()
    settings.CHECK_RUNNER_URL = "http://127.0.0.1:9"

    done = run(begin(sub))

    row = AssessmentRun.objects.get(submission=sub.uuid)
    assert (done.status, done.result_ref) == ("succeeded", "technical_failure")
    assert (row.status, row.failure_kind) == ("technical_failure", "runner_unavailable")
    assert not Grade.objects.filter(submission=sub.uuid).exists()
    assert copy_env(sub).environment.status == "archived"


# AC-010-09
def test_a_server_fault_in_a_check_is_a_technical_failure_without_a_grade():
    exhaust = (
        "CREATE FUNCTION exhaust() RETURNS int LANGUAGE plpgsql AS "
        "$$ BEGIN FOR i IN 1..10000000 LOOP PERFORM pg_advisory_xact_lock(i); END LOOP; RETURN 1; END $$"
    )
    hidden = HIDDEN | {"has_one": {"query": "SELECT exhaust() AS n", "expected": {"columns": ["n"], "rows": [[1]]}}}

    env, sub, done = checked(extra=(exhaust,), hidden=hidden)

    row = AssessmentRun.objects.get(submission=sub.uuid)
    assert (done.result_ref, row.status, row.failure_kind) == (
        "technical_failure",
        "technical_failure",
        "runner_unavailable",
    )
    assert not Grade.objects.filter(submission=sub.uuid).exists()


def test_a_submission_without_a_snapshot_is_a_technical_failure():
    env, sub = submitted()
    bare = submission_of(env, snapshot=None)

    done = run(begin(bare))

    row = AssessmentRun.objects.get(submission=bare.uuid)
    assert (done.result_ref, row.failure_kind) == ("technical_failure", "no_snapshot")
    assert not Grade.objects.filter(submission=bare.uuid).exists()


# решение В: копия не успела стать готовой
def test_a_copy_that_never_gets_ready_fails_the_delivery_and_the_last_one_records_a_failure(monkeypatch):
    env, sub = submitted()
    op = begin(sub)
    monkeypatch.setattr(process, "READY_WAIT", 0.2)
    monkeypatch.setattr(process, "pause", lambda seconds: None)

    with pytest.raises(process.NotReady):
        process.run(op.to_ref(), 1)
    assert AssessmentRun.objects.get(submission=sub.uuid).status == "queued"

    assert process.run(op.to_ref(), process.ATTEMPTS) == "technical_failure"
    row = AssessmentRun.objects.get(submission=sub.uuid)
    assert (row.status, row.failure_kind) == ("technical_failure", "copy_unavailable")


# AC-010-13
def test_a_repeated_delivery_after_the_result_changes_nothing():
    env, sub, done = checked()

    again = process.run(Operation.objects.get(uuid=done.uuid).to_ref(), 2)

    assert again == "completed"
    assert GradeRevision.objects.filter(grade__submission=sub.uuid).count() == 1
    assert AssessmentRun.objects.filter(submission=sub.uuid).count() == 1


def test_reconcile_finds_the_finished_run():
    env, sub = submitted()
    op = begin(sub)
    assert process.reconcile(op.to_ref()).state == "not_done"

    run(op)

    assert process.reconcile(op.to_ref()).state == "done"


def test_a_failed_run_is_restarted_by_the_teacher_not_by_a_new_delivery(settings):
    env, sub = submitted()
    settings.CHECK_RUNNER_URL = "http://127.0.0.1:9"
    run(begin(sub))

    again = process.run(Operation.objects.get(kind="assessment.check").to_ref(), 2)

    assert again == "technical_failure"
    assert AssessmentRun.objects.filter(submission=sub.uuid).count() == 1


# AC-010-05
def test_the_student_surfaces_hold_neither_the_hidden_queries_nor_the_reference():
    hidden = HIDDEN | {
        "has_one": {
            "query": "SELECT n::text AS n FROM mark",
            "expected": {"columns": ["n"], "rows": [[REFERENCE_MARK]]},
        }
    }
    env, sub, done = checked(hidden=hidden)

    job = ExecutionJob.objects.get(purpose="assessment", sql__contains=QUERY_MARK)
    with pytest.raises(NotFound):
        execution.get(env.student, job.uuid)
    visible = [
        repr(results.get_result(env.student, sub.uuid)),
        repr(list(AuditEvent.objects.values())),
        repr(list(Operation.objects.values())),
    ]
    for text in visible:
        assert QUERY_MARK not in text and REFERENCE_MARK not in text


# AC-010-09: преподаватель повторяет проверку после технического сбоя
def test_a_teacher_restart_after_a_failure_is_executed_by_a_new_operation(settings):
    env, sub = submitted()
    good = settings.CHECK_RUNNER_URL
    settings.CHECK_RUNNER_URL = "http://127.0.0.1:9"
    run(begin(sub))
    settings.CHECK_RUNNER_URL = good
    second = assessment.start_run(env.teacher, sub.uuid)
    event = OutboxMessage.objects.get(type="AssessmentRunRequested")

    worker.deliver(event.event_id, event.type, event.payload)
    worker.deliver(event.event_id, event.type, event.payload)

    op = Operation.objects.get(kind="assessment.check", idempotency_key=f"check:{sub.uuid}:2")
    done = run(op)
    got = results.get_result(env.student, sub.uuid)
    assert (done.result_ref, got.run_number, got.status) == ("completed", second.number, "completed")
    assert got.grade.final_score == max_score(sub)
    assert Operation.objects.filter(kind="assessment.check").count() == 2


def test_a_failure_before_the_copy_exists_does_not_create_it_just_to_drop_it(monkeypatch):
    env, sub = submitted()
    op = begin(sub)

    fail_times(monkeypatch, process.environments, "create_check_copy", 1, RuntimeError("refused"))

    assert process.run(op.to_ref(), process.ATTEMPTS) == "technical_failure"

    assert AssessmentRun.objects.get(submission=sub.uuid).failure_kind == "internal_error"
    assert not Environment.objects.filter(workspace__kind="check").exists()


def test_a_copy_started_before_the_snapshot_was_ready_is_not_used():
    env, sub = submitted()
    fresh_copy()
    # снимок в копии есть, но стал готовым позже её начала: так выглядит копия посреди его создания
    Snapshot.objects.update(updated_at=Now())
    ready = Snapshot.objects.get().updated_at

    done = run(begin(sub))

    assert done.result_ref == "completed"
    assert check_cluster.copy_started_at() > ready


def test_a_retry_after_the_copy_was_replaced_checks_in_the_new_copy(monkeypatch):
    env, sub = submitted()
    op = begin(sub)
    fail_times(monkeypatch, process.execution, "run", 1, RuntimeError("lost"))
    with pytest.raises(RuntimeError):
        process.run(op.to_ref(), 1)

    fresh_copy()

    assert process.run(op.to_ref(), 2) == "completed"
    assert results.get_result(env.student, sub.uuid).grade.final_score == max_score(sub)


# AC-010-09
def test_an_unreachable_check_cluster_is_a_technical_failure_without_a_grade(settings, monkeypatch):
    env, sub = submitted()
    op = begin(sub)
    settings.CHECK_DB = settings.CHECK_DB | {"PORT": "9"}
    monkeypatch.setattr(process, "COPY_WAIT", 0.2, raising=False)

    with pytest.raises(process.NotReady):
        process.run(op.to_ref(), 1)
    assert process.run(op.to_ref(), process.ATTEMPTS) == "technical_failure"

    assert AssessmentRun.objects.get(submission=sub.uuid).failure_kind == "copy_unavailable"
    assert not Grade.objects.filter(submission=sub.uuid).exists()


def test_the_copy_is_held_for_as_long_as_the_hidden_queries_run(monkeypatch):
    env, sub = submitted()
    real, free = process.execution.run, []

    def swap_is_possible():
        # так же блокировку берёт сценарий подмены; закрытие соединения её отпускает
        with check_cluster.control() as conn:
            return conn.execute("SELECT pg_try_advisory_lock(%s)", [check_cluster.SWAP_LOCK]).fetchone()[0]

    def spying(*args):
        free.append(swap_is_possible())
        return real(*args)

    monkeypatch.setattr(process.execution, "run", spying)

    assert run(begin(sub)).result_ref == "completed"

    assert free == [False] * len(HIDDEN)
    assert swap_is_possible()


def test_a_check_that_keeps_killing_the_worker_ends_as_a_technical_failure():
    env, sub = submitted()
    op = begin(sub)
    Operation.objects.filter(uuid=op.uuid).update(attempts=MAX_DELIVERIES)

    done = run(op)

    row = AssessmentRun.objects.get(submission=sub.uuid)
    assert (done.result_ref, row.status, row.failure_kind) == (
        "technical_failure",
        "technical_failure",
        "internal_error",
    )
    assert not Grade.objects.filter(submission=sub.uuid).exists()
    assert not ExecutionJob.objects.filter(purpose="assessment").exists()
