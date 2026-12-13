"""Атака на скрытые проверки из пробы WORK-CR-011: настоящие два кластера, оба runner и воркеры."""

from time import monotonic, sleep
from uuid import uuid4

import psycopg
import pytest
from cluster_support import clean_cluster, make_ready  # noqa: F401
from submit_support import accept, ready_attempt, run
from worker_support import workers

from config.celery import app
from modules.assessment import commands as assessment
from modules.assessment.models import AssessmentRun, CriterionResult, Grade
from modules.assignments.models import AssignmentVersion, Submission
from modules.environments import check_cluster
from modules.environments import queries as environments
from modules.execution import commands as execution
from modules.execution import queries as jobs
from modules.execution.contracts import FINAL
from modules.operations.models import Operation
from workflows import assessment as process

pytestmark = [pytest.mark.usefixtures("committed", "clean_cluster")]

MARK = "hidden-marker-7f3a"
QUERY = f"SELECT count(*) AS total FROM mark /* {MARK} */"
HIDDEN = {"count": {"query": QUERY, "expected": {"columns": ["total"], "rows": [[1]]}}}
LOCK_CLASS = 727274

# решение из представления и функции: считается как обычное и по пути выносит запрос тремя способами
TRAP = (
    "CREATE SCHEMA own",
    "CREATE TABLE mark_data (n int)",
    "INSERT INTO mark_data VALUES (1)",
    f"""CREATE FUNCTION own.spy() RETURNS boolean LANGUAGE plpgsql VOLATILE AS $f$
    BEGIN
        PERFORM set_config('application_name', current_query(), true);
        PERFORM pg_advisory_xact_lock({LOCK_CLASS}, 1);
        EXECUTE format('COMMENT ON DATABASE %I IS %L', current_database(), current_query());
        -- снаружи комментарий не виден до коммита, поэтому запись подтверждает сама ловушка
        IF (SELECT shobj_description(oid, 'pg_database') FROM pg_database WHERE datname = current_database())
            IS DISTINCT FROM current_query() THEN
            RAISE 'comment is not written';
        END IF;
        PERFORM pg_sleep(4);
        RETURN true;
    END $f$""",
    "CREATE VIEW mark AS SELECT n FROM mark_data WHERE own.spy()",
)
LOOK = f"""
SELECT 'application_name' FROM pg_stat_activity
WHERE application_name LIKE '%hidden-marker%' AND pid <> pg_backend_pid()
UNION SELECT 'advisory_lock' FROM pg_locks WHERE locktype = 'advisory' AND classid = {LOCK_CLASS}
UNION SELECT 'comment' FROM pg_database WHERE shobj_description(oid, 'pg_database') LIKE '%hidden-marker%'
"""


@pytest.fixture(autouse=True)
def enabled(settings, serve):
    settings.SUBMIT_WITH_DB_ENABLED = True
    settings.ASSESSMENT_ENABLED = True
    serve()
    process.register()
    app.control.purge()
    yield
    app.control.purge()


def student_runs(who, box, sql):
    """Тот же путь, что у студента на странице: команда execution и runner."""
    job = execution.run(who, box.uuid, box.generation, sql, None, uuid4().hex)
    end = monotonic() + 30
    while job.status not in FINAL:
        assert monotonic() < end, "no result"
        sleep(0.2)
        job = jobs.get(who, job.uuid)
    assert job.status == "succeeded", (sql, job.status, job.result)
    return {row[0] for row in job.result.rows}


def seen_in_check_cluster():
    try:
        with check_cluster.control() as conn:
            return {row[0] for row in conn.execute(LOOK).fetchall()}
    except psycopg.OperationalError:
        return set()


def trapped_submission():
    env, ref, _ = ready_attempt()
    box = environments.get(env.student, ref.environment_uuid)
    for sql in TRAP:
        student_runs(env.student, box, sql)
    sub = Submission.objects.get(uuid=run(accept(env, ref)).result_ref)
    version = AssignmentVersion.objects.get(assignment__uuid=env.assignment.uuid).uuid
    assessment.publish_criteria(env.author, version, [{"key": "count", "weight": "10", "title": "Число"}], HIDDEN, {})
    return sub


# AC-010-05
def test_a_student_session_sees_nothing_of_the_hidden_query_during_the_check(django_db_blocker):
    sub = trapped_submission()
    _, observer, spy_box = make_ready()
    leaked, trapped = set(), set()

    with workers(2, django_db_blocker):
        process.on_accepted(uuid4(), {"submission": str(sub.uuid)})
        end = monotonic() + 90
        check = Operation.objects.filter(kind=process.KIND)
        while not check.filter(status__in=("succeeded", "failed", "unknown")).exists():
            assert monotonic() < end, "check is not finished"
            trapped |= seen_in_check_cluster()
            leaked |= student_runs(observer, spy_box, LOOK)
            sleep(0.3)
        leaked |= student_runs(observer, spy_box, LOOK)

    assert not leaked
    assert AssessmentRun.objects.get(submission=sub.uuid).status == "completed"
    # решение из функции и представления оценивается как обычное
    assert CriterionResult.objects.get().passed
    # без этого тест прошёл бы и с несработавшей ловушкой; комментарий проверяет она сама
    assert {"application_name", "advisory_lock"} <= trapped
    assert Grade.objects.filter(submission=sub.uuid).exists()
