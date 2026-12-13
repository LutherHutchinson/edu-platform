"""Проверки не блокируют провижининг копий: настоящие PostgreSQL, Redis, Celery и runner (WORK-M1A-003)."""

from time import monotonic, sleep
from uuid import uuid4

import pytest
from check_support import fresh_copy
from cluster_support import clean_cluster, db_of  # noqa: F401
from submit_support import accept, ready_attempt, run, student_sql
from worker_support import workers

from config.celery import app
from modules.assessment import commands as assessment
from modules.assessment.models import AssessmentRun
from modules.assignments.models import AssignmentVersion, Submission
from modules.operations.models import Operation
from workflows import assessment as process

pytestmark = [pytest.mark.usefixtures("committed", "clean_cluster")]

SLOTS = 2
CHECKS = 2 * SLOTS
HIDDEN = {"count": {"query": "SELECT count(*) AS total FROM mark", "expected": {"columns": ["total"], "rows": [[1]]}}}


@pytest.fixture(autouse=True)
def clean_queues():
    app.control.purge()
    yield
    app.control.purge()


@pytest.fixture(autouse=True)
def enabled(settings, serve, monkeypatch):
    settings.SUBMIT_WITH_DB_ENABLED = True
    settings.ASSESSMENT_ENABLED = True
    serve()
    process.register()
    # без этого тупик длился бы две минуты
    monkeypatch.setattr(process, "READY_WAIT", 4)


def submitted():
    env, ref, box = ready_attempt()
    student_sql(db_of(box), "CREATE TABLE mark (n int)", "INSERT INTO mark VALUES (1)")
    sub = Submission.objects.get(uuid=run(accept(env, ref)).result_ref)
    version = AssignmentVersion.objects.get(assignment__uuid=env.assignment.uuid).uuid
    assessment.publish_criteria(env.author, version, [{"key": "count", "weight": "10", "title": "Число"}], HIDDEN, {})
    return sub


def begin_all():
    subs = [submitted() for _ in range(CHECKS)]
    fresh_copy()
    for sub in subs:
        payload = {"submission": str(sub.uuid), "enrollment": str(uuid4()), "assignment": str(uuid4())}
        process.on_accepted(uuid4(), payload)
    return subs


def wait_all(subs, timeout=40):
    end = monotonic() + timeout
    while monotonic() < end:
        ops = Operation.objects.filter(kind="assessment.check")
        if ops.count() == len(subs) and not ops.exclude(status__in=("succeeded", "failed", "unknown")).exists():
            return ops
        sleep(0.3)
    raise AssertionError([(o.status, o.attempts) for o in Operation.objects.filter(kind="assessment.check")])


# число проверок вдвое больше слотов: ожидающие обработчики не должны занимать слоты провижининга
def test_checks_above_slot_count_all_complete_without_retries(django_db_blocker):
    subs = begin_all()

    with workers(SLOTS, django_db_blocker):
        ops = wait_all(subs)

    assert {o.status for o in ops} == {"succeeded"}
    assert {o.attempts for o in ops} == {1}
    assert AssessmentRun.objects.filter(status="completed").count() == len(subs)
