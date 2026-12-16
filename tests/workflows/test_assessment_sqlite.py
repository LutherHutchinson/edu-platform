"""WORK-M1B-002, срез 4: сквозное оценивание SQLite-отправки через настоящий контейнер runner-sqlite."""

import hashlib
from decimal import Decimal
from uuid import uuid4

import pytest
from assignment_support import attempt_setup, content, make_course, new_assignment
from env_support import SCRIPT, make_template
from web import get, signed_in

from modules.assessment import commands as assessment
from modules.assessment import queries as results
from modules.assessment.models import AssessmentRun, Grade
from modules.assignments import commands as assignments
from modules.assignments.exceptions import ValidationError
from modules.assignments.models import AssignmentVersion, Submission
from modules.environments import queries as env_queries
from modules.environments.contracts import ENGINE_VERSIONS, POSTGRESQL, PRACTICE, SQLITE
from modules.environments.models import EnvironmentGeneration, EnvironmentTemplate, Snapshot
from modules.environments.provisioner import for_kind
from modules.execution import commands as execution
from modules.operations import worker
from modules.operations.models import Operation
from workflows import assessment as process

pytestmark = pytest.mark.django_db

PINNED_VERSION = ENGINE_VERSIONS[SQLITE]

HIDDEN = {
    "dialect": {
        "query": "SELECT sqlite_version() AS ver, count(*) AS total FROM mark",
        "expected": {"columns": ["ver", "total"], "rows": [[PINNED_VERSION, 1]]},
    },
    "value": {
        "query": "SELECT round(avg(n) + 2.5, 1) AS avg_n, title FROM mark WHERE n = 1",
        "expected": {
            "columns": ["avg_n", "title"],
            "column_types": ["numeric", "text"],
            "rows": [["3.5", "sqlite-ok"]],
        },
    },
}


@pytest.fixture(autouse=True)
def enabled(settings, monkeypatch):
    settings.SUBMIT_WITH_DB_ENABLED = True
    settings.ASSESSMENT_ENABLED = True
    process.register()

    def step(seconds):
        for kind in ("environments.provision", "environments.drop"):
            for op in Operation.objects.filter(kind=kind, status="queued"):
                worker.execute(op.uuid)

    monkeypatch.setattr(process, "pause", step)
    yield
    for gen in EnvironmentGeneration.objects.filter(environment__engine=SQLITE):
        for_kind(PRACTICE, SQLITE, gen.number).drop(gen.db_name)
    for snap in Snapshot.objects.filter(environment__engine=SQLITE):
        for_kind(PRACTICE, SQLITE, 1).drop(snap.db_name)


def sqlite_template(script=SCRIPT):
    return EnvironmentTemplate.objects.create(
        engine=SQLITE,
        engine_version=PINNED_VERSION,
        init_script=script,
        checksum=hashlib.sha256(script.encode()).hexdigest(),
    )


def run_queued(kind):
    for op in Operation.objects.filter(kind=kind, status="queued"):
        worker.execute(op.uuid)


STUDENT_SQL = "CREATE TABLE mark (n INTEGER PRIMARY KEY, title TEXT); INSERT INTO mark VALUES (1, 'sqlite-ok');"


def submitted_sqlite(extra_sql=STUDENT_SQL):
    env = attempt_setup(template=sqlite_template())
    attempt = assignments.start_attempt(env.student, env.offering.uuid, env.assignment.uuid)
    run_queued("environments.provision")
    box = env_queries.get(env.student, attempt.environment_uuid)
    assert (box.status, box.engine, box.engine_version) == ("ready", SQLITE, PINNED_VERSION)

    job = execution.run(env.student, box.uuid, box.generation, extra_sql, None, f"work:{attempt.uuid}")
    assert job.status == "succeeded"

    assignments.save_answer(env.student, attempt.uuid, "main", extra_sql, None)
    submit_op = assignments.accept_submit(env.student, attempt.uuid, 1, f"sub:{attempt.uuid}")
    worker.execute(submit_op.uuid)
    sub = Submission.objects.get(uuid=Operation.objects.get(uuid=submit_op.uuid).result_ref)

    version = AssignmentVersion.objects.get(assignment__uuid=env.assignment.uuid)
    criteria = [
        {"key": "dialect", "weight": "6", "title": "Диалект и число строк"},
        {"key": "value", "weight": "4", "title": "Содержимое"},
    ]
    assessment.publish_criteria(env.author, version.uuid, criteria, HIDDEN, {})
    return env, box, sub


def check_submission(sub):
    process.on_accepted(uuid4(), {"submission": str(sub.uuid)})
    op = Operation.objects.get(kind="assessment.check", idempotency_key=f"check:{sub.uuid}")
    worker.execute(op.uuid)
    run_queued("environments.drop")
    return Operation.objects.get(uuid=op.uuid)


def test_sqlite_submission_is_graded_end_to_end_in_the_pinned_sqlite_runner():
    env, box, sub = submitted_sqlite()
    assert (sub.engine, sub.engine_version) == (SQLITE, PINNED_VERSION)

    done = check_submission(sub)

    assert (done.status, done.result_ref) == ("succeeded", "completed")
    got = results.get_result(env.student, sub.uuid)
    assert got.status == "completed" and got.failure_kind == ""
    assert [(c.key, c.passed) for c in got.criteria] == [("dialect", True), ("value", True)]
    assert got.grade.final_score == Decimal("10.00")

    copy_gen = EnvironmentGeneration.objects.get(environment__workspace__kind="check")
    assert not for_kind("check", SQLITE, copy_gen.number).ready(copy_gen.db_name)

    after = execution.run(env.student, box.uuid, box.generation, "SELECT count(*) FROM mark", None, f"after:{box.uuid}")
    assert (after.status, after.result.rows) == ("succeeded", [[1]])


def test_sqlite_submission_with_mismatched_version_is_deferred_and_explained(monkeypatch):
    env, _, sub = submitted_sqlite()
    monkeypatch.setitem(ENGINE_VERSIONS, SQLITE, "3.99.0")

    done = check_submission(sub)

    assert (done.status, done.result_ref) == ("succeeded", "technical_failure")
    run_row = AssessmentRun.objects.get(submission=sub.uuid)
    assert (run_row.status, run_row.failure_kind) == ("technical_failure", "engine_version_mismatch")
    assert not Grade.objects.filter(submission=sub.uuid).exists()
    assert not EnvironmentGeneration.objects.filter(environment__workspace__kind="check").exists()

    student_url = f"/my/courses/{env.offering.uuid}/practices/{env.assignment.uuid}/submission"
    student_html = get(signed_in(env.student), student_url).content.decode()
    assert "Технический сбой проверки" in student_html and "версия СУБД" in student_html
    assert "engine_version_mismatch" not in student_html

    teacher_url = f"/teaching/{env.offering.uuid}/submissions/{sub.uuid}"
    teacher_html = get(signed_in(env.teacher), teacher_url).content.decode()
    assert "Технический сбой проверки" in teacher_html and "версия СУБД" in teacher_html
    assert "engine_version_mismatch" not in teacher_html


@pytest.mark.parametrize(
    ("tpl_fn", "claimed_engine"),
    [(sqlite_template, POSTGRESQL), (make_template, SQLITE)],
)
def test_publishing_assignment_version_with_spoofed_engine_is_rejected(tpl_fn, claimed_engine):
    author = content()
    course = make_course()
    task = new_assignment(author, course)
    tpl = tpl_fn()

    with pytest.raises(ValidationError):
        assignments.publish_version(author, task.uuid, "Условие", claimed_engine, tpl.uuid, Decimal("10"), 3)

    assert not AssignmentVersion.objects.filter(assignment__uuid=task.uuid).exists()


def test_sqlite_practice_page_hides_session_controls():
    env, _, _ = submitted_sqlite()
    task2 = new_assignment(env.author, env.course)
    assignments.publish_version(env.author, task2.uuid, "Условие", SQLITE, sqlite_template().uuid, Decimal("10"), 3)
    from assignment_support import open_assignment

    open_assignment(env.teacher, env.offering, task2)
    assignments.start_attempt(env.student, env.offering.uuid, task2.uuid)
    run_queued("environments.provision")

    url = f"/my/courses/{env.offering.uuid}/practices/{task2.uuid}"
    html = get(signed_in(env.student), url).content.decode()

    assert "Выполнить" in html
    assert "Начать сессию" not in html and "/session" not in html
