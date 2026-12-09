from decimal import Decimal as D
from uuid import uuid4

import pytest
from assessment_support import service, submission_of
from assignment_support import attempt_setup, content
from people import actor, guest

from modules.assessment import commands, queries
from modules.assessment.exceptions import Conflict, Forbidden, NotFound, ValidationError
from modules.assignments.models import AssignmentVersion

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def enabled(settings):
    settings.ASSESSMENT_ENABLED = True


def started(options=None, tests=None):
    env = attempt_setup()
    version = AssignmentVersion.objects.get(assignment__uuid=env.assignment.uuid).uuid
    criteria = [{"key": "count", "weight": "3", "title": "Число"}, {"key": "sum", "weight": "7", "title": "Сумма"}]
    commands.publish_criteria(env.author, version, criteria, tests or HIDDEN, options or {})
    return env, commands.start_run(service(), submission_of(env).uuid)


HIDDEN = {
    "count": {"query": "SELECT count(*) AS n FROM secret_table", "expected": {"columns": ["n"], "rows": [[3]]}},
    "sum": {"query": "SELECT x, y FROM t", "expected": {"columns": ["x", "y"], "rows": [[1, "a"], [2, "b"]]}},
}


def ok(columns, rows):
    return {"status": "succeeded", "columns": [{"name": c, "type": "int4"} for c in columns], "rows": rows,
            "truncated": False, "error_code": ""}  # fmt: skip


GOOD = {"count": ok(["n"], [["3"]]), "sum": ok(["x", "y"], [[2, "b"], [1, "a"]])}


def test_the_service_gets_the_hidden_queries_without_the_reference():
    _, run = started()

    got = queries.get_checks(service(), run.uuid)

    assert [(c.key, c.query) for c in got] == [
        ("count", "SELECT count(*) AS n FROM secret_table"),
        ("sum", "SELECT x, y FROM t"),
    ]
    assert "expected" not in repr(got) and "rows" not in repr(got)


@pytest.mark.parametrize("who", ["student", "teacher", "content", "guest", "admin"])
def test_only_the_service_reads_the_checks_and_judges(who):
    env, run = started()
    people = {
        "student": env.student,
        "teacher": env.teacher,
        "content": content(),
        "guest": guest(),
        "admin": actor("admin"),
    }

    with pytest.raises(Forbidden):
        queries.get_checks(people[who], run.uuid)
    with pytest.raises(Forbidden):
        queries.judge(people[who], run.uuid, GOOD)


def test_an_unknown_run_is_not_found():
    with pytest.raises(NotFound):
        queries.get_checks(service(), uuid4())
    with pytest.raises(NotFound):
        queries.judge(service(), uuid4(), GOOD)


def test_the_checks_of_a_finished_run_are_not_given_out():
    _, run = started()
    commands.record_failure(service(), run.uuid, "runner_unavailable")

    with pytest.raises(Conflict):
        queries.get_checks(service(), run.uuid)


# AC-010-02
def test_equal_behaviour_is_accepted_whatever_the_text_of_the_solution_was():
    _, run = started()

    got = queries.judge(service(), run.uuid, GOOD)

    assert got["count"] == {"passed": True, "timeout": False, "message": "Проверка пройдена"}
    assert got["sum"]["passed"] is True


# AC-010-04: диагностика без скрытых тестов и эталона
def test_a_wrong_result_fails_the_criterion_with_a_message_that_reveals_nothing():
    _, run = started()
    wrong = GOOD | {"count": ok(["n"], [["99"]])}

    got = queries.judge(service(), run.uuid, wrong)

    assert got["count"]["passed"] is False and got["count"]["timeout"] is False
    for text in ("99", "3", "secret_table", "SELECT", "expected"):
        assert text not in got["count"]["message"]


def test_a_query_that_fails_on_the_database_of_the_student_fails_the_criterion_without_the_dbms_text():
    _, run = started()
    broken = {"status": "sql_error", "columns": [], "rows": [], "truncated": False, "error_code": "42P01"}

    got = queries.judge(service(), run.uuid, GOOD | {"count": broken})

    assert got["count"]["passed"] is False and got["count"]["timeout"] is False
    assert "42P01" not in got["count"]["message"] and "secret_table" not in got["count"]["message"]


# AC-010-10
def test_a_timeout_is_the_result_of_the_solution():
    _, run = started()
    slow = {"status": "cancelled", "columns": [], "rows": [], "truncated": False, "error_code": "timeout"}

    got = queries.judge(service(), run.uuid, GOOD | {"sum": slow})

    assert (got["sum"]["passed"], got["sum"]["timeout"]) == (False, True)
    assert got["count"]["passed"] is True


def test_a_truncated_result_cannot_match():
    _, run = started()

    got = queries.judge(service(), run.uuid, GOOD | {"count": ok(["n"], [["3"]]) | {"truncated": True}})

    assert got["count"]["passed"] is False


# AC-010-12
def test_the_options_of_the_criteria_decide_whether_the_row_order_matters():
    _, free = started()
    _, strict = started(options={"ordered": True})

    assert queries.judge(service(), free.uuid, GOOD)["sum"]["passed"] is True
    assert queries.judge(service(), strict.uuid, GOOD)["sum"]["passed"] is False


@pytest.mark.parametrize(
    "bad",
    [
        {},
        {"count": GOOD["count"]},
        GOOD | {"extra": GOOD["count"]},
        GOOD | {"count": {"status": "infra_error", "columns": [], "rows": [], "truncated": False, "error_code": "x"}},
        GOOD | {"count": {"status": "unknown", "columns": [], "rows": [], "truncated": False, "error_code": ""}},
        GOOD | {"count": {"status": "cancelled", "columns": [], "rows": [], "truncated": False, "error_code": "other"}},
        GOOD | {"count": {"status": "succeeded"}},
        GOOD | {"count": ok(["n"], "x")},
        "x",
        None,
    ],
)
def test_malformed_results_and_infrastructure_failures_are_not_judged(bad):
    _, run = started()

    with pytest.raises(ValidationError):
        queries.judge(service(), run.uuid, bad)


def test_the_verdict_is_accepted_by_record_result_and_gives_the_score():
    _, run = started()
    wrong = GOOD | {"count": ok(["n"], [["99"]])}

    graded = commands.record_result(service(), run.uuid, queries.judge(service(), run.uuid, wrong))

    assert (graded.raw_score, graded.final_score) == (D("7"), D("7.00"))
