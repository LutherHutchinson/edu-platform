from datetime import timedelta
from decimal import Decimal as D
from uuid import uuid4

import pytest
from assessment_support import DUE, hidden_tests, outcomes, published, service, submission_of
from assignment_support import attempt_setup, content
from course_support import ADMIN, make_offering, make_teacher
from django.db import connection, transaction
from people import actor, guest

from modules.assessment import commands, queries
from modules.assessment.exceptions import Conflict, Forbidden, NotFound, ValidationError
from modules.assessment.models import AssessmentRun, CriterionResult, Grade, GradeRevision
from modules.assignments import commands as assignments
from modules.assignments.models import AssignmentVersion, LatePolicyVersion
from modules.audit import queries as audit
from modules.audit.contracts import ObjectRef

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def enabled(settings):
    settings.ASSESSMENT_ENABLED = True


def started(env=None, weights=("3", "7"), **kw):
    env = env or attempt_setup()
    published(env, weights)
    sub = submission_of(env, **kw)
    return env, sub, commands.start_run(service(), sub.uuid)


# AC-010-01
def test_a_result_creates_the_criterion_results_the_grade_and_the_first_automatic_revision():
    env, sub, run = started()

    got = commands.record_result(service(), run.uuid, outcomes())

    assert (got.submission, got.number, got.source) == (sub.uuid, 1, "auto")
    assert (got.raw_score, got.penalty_percent, got.final_score) == (D("10"), D("0"), D("10.00"))
    grade = Grade.objects.get()
    assert (grade.enrollment, grade.assignment, grade.current_revision) == (sub.enrollment, env.assignment.uuid, 1)
    assert AssessmentRun.objects.get().status == "completed"
    scores = dict(CriterionResult.objects.values_list("criterion_key", "score"))
    assert scores == {"count": D("3"), "sum": D("7")}
    actions = [e.action for e in audit.events_for(ADMIN, ObjectRef("assessment_run", run.uuid))]
    assert actions == ["assessment.run_started", "assessment.result_recorded"]


def test_edu_app_records_a_result_for_published_criteria():
    _, sub, run = started()
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET LOCAL ROLE edu_app")
        got = commands.record_result(service(), run.uuid, outcomes())
        cursor.execute("RESET ROLE")

    assert (got.submission, got.final_score) == (sub.uuid, D("10.00"))
    assert AssessmentRun.objects.get(uuid=run.uuid).status == "completed"


def test_the_raw_score_is_the_share_of_the_weights_of_the_passed_criteria():
    _, _, run = started()

    got = commands.record_result(service(), run.uuid, outcomes(count=False))

    assert (got.raw_score, got.final_score) == (D("7"), D("7.00"))


def test_the_raw_score_is_not_rounded_before_the_final_score_is_taken():
    _, _, run = started(weights=("1", "2"))

    got = commands.record_result(service(), run.uuid, outcomes(total=False))

    assert got.raw_score == D("3.333333")
    assert got.final_score == D("3.33")


# AC-010-16
def test_a_late_submission_gets_the_penalty_of_the_policy_pinned_to_it():
    env = attempt_setup()
    ref = assignments.set_late_policy(
        env.teacher, env.offering.uuid, env.assignment.uuid, "deduction",
        {"percent_per_day": 10, "max_penalty": 50}, None,
    )  # fmt: skip
    policy = LatePolicyVersion.objects.get(uuid=ref.uuid)
    _, _, run = started(
        env, weights=("9", "1"), late=True, policy=policy, due_at=DUE, accepted_at=DUE + timedelta(days=2)
    )
    assignments.set_late_policy(env.teacher, env.offering.uuid, env.assignment.uuid, "manual", {}, 1)

    got = commands.record_result(service(), run.uuid, outcomes(total=False))

    assert (got.raw_score, got.penalty_percent, got.final_score) == (D("9"), D("20"), D("7.20"))


# AC-010-17
def test_a_late_submission_under_a_cap_is_limited_to_the_share_of_the_maximum():
    env = attempt_setup()
    ref = assignments.set_late_policy(
        env.teacher, env.offering.uuid, env.assignment.uuid, "cap", {"cap_percent": 70}, None
    )
    policy = LatePolicyVersion.objects.get(uuid=ref.uuid)
    _, _, run = started(
        env, weights=("9", "1"), late=True, policy=policy, due_at=DUE, accepted_at=DUE + timedelta(hours=3)
    )

    got = commands.record_result(service(), run.uuid, outcomes(total=False))

    assert (got.raw_score, got.penalty_percent, got.final_score) == (D("9"), D("0"), D("7.00"))


# AC-010-10
def test_a_timeout_of_the_solution_is_a_failed_criterion_not_a_technical_failure():
    _, sub, run = started()
    timed_out = {"passed": False, "timeout": True, "message": "превышен лимит времени"}

    got = commands.record_result(service(), run.uuid, outcomes(total=True) | {"count": timed_out})

    assert got.final_score == D("7.00")
    assert AssessmentRun.objects.get().status == "completed"
    row = CriterionResult.objects.get(criterion_key="count")
    assert (row.passed, row.timed_out, row.score) == (False, True, D("0"))


# AC-010-13
def test_a_repeated_result_for_the_same_run_returns_the_same_revision():
    _, _, run = started()
    first = commands.record_result(service(), run.uuid, outcomes())

    again = commands.record_result(service(), run.uuid, outcomes())

    assert again == first
    assert GradeRevision.objects.count() == 1 and CriterionResult.objects.count() == 2


# AC-010-15
def test_a_late_automatic_result_does_not_override_a_manual_revision():
    env, sub, first = started()
    commands.record_result(service(), first.uuid, outcomes(count=False))
    grade = Grade.objects.get()
    commands.revise_grade(env.teacher, grade.uuid, D("9"), "засчитано вручную", 1)
    second = commands.start_run(env.teacher, sub.uuid)

    late = commands.record_result(service(), second.uuid, outcomes())

    assert (late.source, late.number) == ("auto", 3)
    grade.refresh_from_db()
    assert grade.current_revision == 2
    assert GradeRevision.objects.get(grade=grade, number=2).final_score == D("9")
    assert commands.revise_grade(env.teacher, grade.uuid, D("8"), "ещё раз", 2).number == 4


def test_a_newer_automatic_result_becomes_current_when_there_is_no_manual_revision():
    env, sub, first = started()
    commands.record_result(service(), first.uuid, outcomes(count=False))
    second = commands.start_run(env.teacher, sub.uuid)

    got = commands.record_result(service(), second.uuid, outcomes())

    assert (got.number, got.final_score) == (2, D("10.00"))
    assert Grade.objects.get().current_revision == 2


@pytest.mark.parametrize(
    "bad",
    [
        {},
        {"count": outcomes()["count"]},
        outcomes() | {"extra": outcomes()["count"]},
        outcomes() | {"count": {"passed": "yes", "timeout": False, "message": "x"}},
        outcomes() | {"count": {"passed": True, "timeout": 1, "message": "x"}},
        outcomes() | {"count": {"passed": True, "timeout": False}},
        outcomes() | {"count": {"passed": True, "timeout": False, "message": "x", "query": "SELECT 1"}},
        outcomes() | {"count": {"passed": True, "timeout": False, "message": "a\x00b"}},
        outcomes() | {"count": {"passed": True, "timeout": False, "message": "x" * 2001}},
        outcomes() | {"count": {"passed": True, "timeout": True, "message": "x"}},
        "x",
        None,
    ],
)
def test_malformed_outcomes_are_refused_and_change_nothing(bad):
    _, _, run = started()

    with pytest.raises(ValidationError):
        commands.record_result(service(), run.uuid, bad)

    assert (Grade.objects.count(), AssessmentRun.objects.get().status) == (0, "queued")


def test_a_submission_without_an_enrollment_is_not_graded():
    env = attempt_setup()
    published(env)
    sub = submission_of(env, enrollment=False)
    run = commands.start_run(service(), sub.uuid)

    with pytest.raises(Conflict):
        commands.record_result(service(), run.uuid, outcomes())

    assert (Grade.objects.count(), AssessmentRun.objects.get().status) == (0, "queued")


# AC-010-09
def test_a_technical_failure_sets_no_grade_and_no_zero_and_the_run_can_be_repeated():
    env, sub, run = started()

    commands.record_failure(service(), run.uuid, "runner_unavailable")

    row = AssessmentRun.objects.get()
    assert (row.status, row.failure_kind) == ("technical_failure", "runner_unavailable")
    assert Grade.objects.count() == 0 and GradeRevision.objects.count() == 0
    second = commands.start_run(env.teacher, sub.uuid)
    assert commands.record_result(service(), second.uuid, outcomes()).final_score == D("10.00")


def test_a_repeated_failure_is_harmless():
    _, _, run = started()
    commands.record_failure(service(), run.uuid, "runner_unavailable")

    commands.record_failure(service(), run.uuid, "runner_unavailable")

    assert AssessmentRun.objects.get().failure_kind == "runner_unavailable"


def test_a_result_cannot_be_recorded_for_a_failed_run_and_a_failure_not_for_a_completed_one():
    _, _, run = started()
    commands.record_failure(service(), run.uuid, "runner_unavailable")
    with pytest.raises(Conflict):
        commands.record_result(service(), run.uuid, outcomes())

    env, _, done = started()
    commands.record_result(service(), done.uuid, outcomes())
    with pytest.raises(Conflict):
        commands.record_failure(service(), done.uuid, "runner_unavailable")


@pytest.mark.parametrize("kind", ["", "Bad Kind", "x" * 51, None, 5])
def test_a_failure_kind_is_a_short_code(kind):
    _, _, run = started()

    with pytest.raises(ValidationError):
        commands.record_failure(service(), run.uuid, kind)


@pytest.mark.parametrize("who", ["student", "teacher", "content", "guest", "admin"])
def test_only_the_service_records_results_and_failures(who):
    env, _, run = started()
    people = {
        "student": env.student,
        "teacher": env.teacher,
        "content": content(),
        "guest": guest(),
        "admin": actor("admin"),
    }

    with pytest.raises(Forbidden):
        commands.record_result(people[who], run.uuid, outcomes())
    with pytest.raises(Forbidden):
        commands.record_failure(people[who], run.uuid, "runner_unavailable")

    assert AssessmentRun.objects.get().status == "queued"


def test_an_unknown_run_is_not_found():
    with pytest.raises(NotFound):
        commands.record_result(service(), uuid4(), outcomes())
    with pytest.raises(NotFound):
        commands.record_failure(service(), uuid4(), "runner_unavailable")


# AC-010-04, 05: результат без запросов и эталона
def test_the_result_shows_scores_and_public_messages_to_the_owner_and_the_teacher_only():
    env, sub, run = started()
    commands.record_result(service(), run.uuid, outcomes(count=False))

    for who in (env.student, env.teacher):
        got = queries.get_result(who, sub.uuid)
        assert (got.run_number, got.status, got.grade.final_score) == (1, "completed", D("7.00"))
        by_key = {c.key: c for c in got.criteria}
        assert (by_key["count"].passed, by_key["count"].message) == (False, "не совпало")
        assert (by_key["sum"].title, by_key["sum"].score) == ("Критерий sum", D("7"))
        assert "SELECT" not in repr(got) and "expected" not in repr(got)
    for stranger in (guest(), actor(user=uuid4()), make_teacher(make_offering()), actor("admin")):
        with pytest.raises(NotFound):
            queries.get_result(stranger, sub.uuid)


def test_the_result_after_a_technical_failure_shows_the_status_and_no_grade():
    env, sub, run = started()
    commands.record_failure(service(), run.uuid, "runner_unavailable")

    got = queries.get_result(env.student, sub.uuid)

    assert (got.status, got.criteria, got.grade) == ("technical_failure", (), None)


def test_the_result_shows_the_current_manual_grade():
    env, sub, run = started()
    commands.record_result(service(), run.uuid, outcomes(count=False))
    commands.revise_grade(env.teacher, Grade.objects.get().uuid, D("9"), "засчитано вручную", 1)

    got = queries.get_result(env.student, sub.uuid)

    assert (got.grade.source, got.grade.final_score) == ("manual", D("9"))


def test_a_submission_without_runs_has_no_result():
    env = attempt_setup()
    sub = submission_of(env)

    assert queries.get_result(env.student, sub.uuid) is None


@pytest.mark.parametrize("count", [18, 19, 24, 50])
def test_many_equal_criteria_all_passed_give_exactly_the_maximum(count):
    env = attempt_setup()
    keys = [f"c{i}" for i in range(count)]
    criteria = [{"key": k, "weight": "1", "title": k} for k in keys]
    version = AssignmentVersion.objects.get(assignment__uuid=env.assignment.uuid).uuid
    commands.publish_criteria(env.author, version, criteria, hidden_tests(keys), {})
    run = commands.start_run(service(), submission_of(env).uuid)
    done = {k: {"passed": True, "timeout": False, "message": "ок"} for k in keys}

    got = commands.record_result(service(), run.uuid, done)

    assert (got.raw_score, got.final_score) == (D("10"), D("10.00"))


def test_the_result_of_a_failed_run_carries_its_failure_kind_and_a_completed_one_none():
    env, sub, run = started()
    commands.record_failure(service(), run.uuid, "engine_version_mismatch")

    assert queries.get_result(env.student, sub.uuid).failure_kind == "engine_version_mismatch"

    second = commands.start_run(env.teacher, sub.uuid)
    commands.record_result(service(), second.uuid, outcomes())

    assert queries.get_result(env.student, sub.uuid).failure_kind == ""
