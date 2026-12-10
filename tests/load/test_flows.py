"""Провижининг, отправка и автоматическая проверка под нагрузкой (WORK-M1A-005, срез 3).

Операции исполняет настоящий Celery-воркер (потоки) через настоящий Redis: в замер входит и доставка. Событие
SubmissionAccepted в проверку передаётся прямым вызовом потребителя, relay outbox не измеряется.
Нужен runner с лимитами выше пилотных (см. test_sql.py).
"""

import time
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from assessment_support import service
from celery.contrib.testing.worker import start_worker
from cluster_support import clean_cluster, db_of  # noqa: F401
from django.db import connections
from env_support import make_template, offering, student
from submit_support import accept, ready_attempt, student_sql

from config.celery import app
from loadtest import driver, plan, stats
from modules.assessment import commands as assessment
from modules.assessment import queries as results
from modules.assignments import queries as assignments
from modules.assignments.models import AssignmentVersion, Submission
from modules.environments import commands as environments
from modules.environments import queries as env_queries
from modules.environments.models import Environment
from modules.operations.models import Operation, OutboxMessage
from workflows import assessment as process

pytestmark = [pytest.mark.load, pytest.mark.usefixtures("committed", "clean_cluster")]

PLAN = plan.load_plan(Path(__file__).parents[2] / "tools/loadtest/scenarios.yaml")
SCENARIOS = {s["id"]: s for s in PLAN["scenarios"]}
REPEATS = PLAN["repeats"]
WAIT = 240
HIDDEN = {
    "count": {"query": "SELECT count(*) AS total FROM mark", "expected": {"columns": ["total"], "rows": [[1]]}},
    "has_one": {"query": "SELECT n FROM mark WHERE n = 1", "expected": {"columns": ["n"], "rows": [[1]]}},
}


@pytest.fixture(autouse=True)
def flags(settings):
    settings.SUBMIT_WITH_DB_ENABLED = True
    settings.ASSESSMENT_ENABLED = True
    process.register()


@pytest.fixture(autouse=True)
def celery():
    app.control.purge()
    with start_worker(app, perform_ping_check=False, loglevel="WARNING", pool="threads", concurrency=32):
        yield
    app.control.purge()


def wait_operation(key, kind, timeout=WAIT):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        op = Operation.objects.filter(kind=kind, idempotency_key=key).first()
        if op is not None and op.status not in ("queued", "running"):
            return op
        time.sleep(0.05)
    return None


def outcome(op, done="succeeded"):
    return "ok" if op is not None and op.status == done else (op.status if op else "timeout")


def verdict(name, summaries, **extra):
    thresholds = SCENARIOS[name]["thresholds"]
    got = plan.judge(summaries, thresholds)
    plan.save(name, {"verdict": got, "repeats": summaries, "thresholds": thresholds} | extra)
    return got


def repeat(task, users, rounds=REPEATS, warmup=1):
    summaries = []
    for n in range(warmup + rounds):
        samples = driver.run_users(task, users, 1, cleanup=connections.close_all)
        if n >= warmup:
            summaries.append(stats.summarize(samples))
    return summaries


# AC-006-01, 10
@pytest.mark.parametrize("scenario", ["provision", "provision_peak"])
def test_environments_are_provisioned_at_once(scenario):
    users = SCENARIOS[scenario]["users"]
    made = []

    def task(user, i):
        who = student()
        user, actor, place, tpl = who[0], who[1], offering(), make_template().uuid
        ref = environments.ensure(actor, user.uuid, place, "sandbox", None, tpl)
        again = environments.ensure(actor, user.uuid, place, "sandbox", None, tpl)
        end = time.monotonic() + WAIT
        while time.monotonic() < end:
            if env_queries.get(actor, ref.uuid).status == "ready":
                made.append((ref.uuid, again.uuid))
                return "ok"
            time.sleep(0.05)
        return "timeout"

    summaries = repeat(task, users)

    assert all(s["count"] == users and not s["errors"] for s in summaries)
    assert all(a == b for a, b in made)
    assert not Environment.objects.filter(status="failed").exists()
    assert verdict(scenario, summaries) != "Inconclusive"


class Batch:
    """Свежие студенты с таблицей в среде, готовой к отправке, и опубликованными критериями."""

    def __init__(self, users):
        self.items, self.subs = [], {}
        for _ in range(users):
            env, ref, box = ready_attempt()
            student_sql(db_of(box), "CREATE TABLE mark (n int)", "INSERT INTO mark VALUES (1)")
            version = AssignmentVersion.objects.get(assignment__uuid=env.assignment.uuid).uuid
            criteria = [
                {"key": "count", "weight": "3", "title": "Число"},
                {"key": "has_one", "weight": "7", "title": "Строка"},
            ]
            assessment.publish_criteria(env.author, version, criteria, HIDDEN, {})
            self.items.append((env, ref))


def wait_uuid(uuid, timeout=WAIT):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        row = Operation.objects.get(uuid=uuid)
        if row.status not in ("queued", "running"):
            return row
        time.sleep(0.05)
    return None


def submit(batch, user):
    env, ref = batch.items[user]
    row = wait_uuid(accept(env, ref).uuid)
    if row is not None and row.status == "succeeded":
        batch.subs[user] = row.result_ref
    return outcome(row)


def assess(batch, user):
    sub = batch.subs[user]
    process.on_accepted(uuid4(), {"submission": sub})
    row = wait_operation(f"check:{sub}", "assessment.check")
    if row is not None and row.status == "succeeded" and row.result_ref != "completed":
        return row.result_ref
    return outcome(row)


def check_submitted(batch, events_before):
    refs = [ref.uuid for _, ref in batch.items]
    assert Submission.objects.filter(attempt__uuid__in=refs).count() == len(refs)
    assert not Environment.objects.filter(frozen_by__isnull=False).exists()
    assert OutboxMessage.objects.filter(type="SubmissionAccepted").count() - events_before == len(refs)


def check_assessed(batch):
    for user, (env, _) in enumerate(batch.items):
        sub = UUID(batch.subs[user])
        got = results.get_result(env.student, sub)
        assert got.status == "completed"
        assert got.grade.final_score == assignments.get_grading_terms(service(), sub).max_score
    assert not Environment.objects.filter(workspace__kind="check").exclude(status="archived").exists()
    for op in Operation.objects.filter(kind="environments.drop"):
        assert wait_uuid(op.uuid).status == "succeeded"


def one_round(users):
    batch = Batch(users)
    events = OutboxMessage.objects.filter(type="SubmissionAccepted").count()
    first = driver.run_users(partial_task(submit, batch), users, 1, cleanup=connections.close_all)
    check_submitted(batch, events)
    second = driver.run_users(partial_task(assess, batch), users, 1, cleanup=connections.close_all)
    check_assessed(batch)
    return first, second


def partial_task(step, batch):
    return lambda user, i: step(batch, user)


# AC-009-01, 03, 13; AC-010-01, 13
@pytest.mark.parametrize(("submit_id", "assess_id"), [("submit", "assessment"), ("submit_peak", "assessment_peak")])
def test_students_submit_and_are_assessed(submit_id, assess_id):
    users = SCENARIOS[submit_id]["users"]
    submits, assessed = [], []
    for n in range(1 + REPEATS):
        first, second = one_round(users)
        if n >= 1:
            submits.append(stats.summarize(first))
            assessed.append(stats.summarize(second))

    for got in (*submits, *assessed):
        assert got["count"] == users and not got["errors"], got
    assert verdict(submit_id, submits) != "Inconclusive"
    assert verdict(assess_id, assessed) != "Inconclusive"


# AC-009-13
def test_parallel_calls_with_one_key_make_one_submission():
    env, ref, box = ready_attempt()
    ops = {accept(env, ref).uuid for _ in range(10)}

    row = wait_uuid(next(iter(ops)))

    assert len(ops) == 1
    assert row.status == "succeeded"
    assert Submission.objects.filter(attempt__uuid=ref.uuid).count() == 1
