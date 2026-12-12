from datetime import timedelta
from decimal import Decimal as D
from uuid import uuid4

import pytest
from assessment_support import DUE, graded, outcomes, published, service, submission_of
from assignment_support import attempt_setup
from course_support import ADMIN, make_offering, make_teacher
from people import actor, guest

from modules.assessment import commands, queries
from modules.assessment.exceptions import Conflict, Forbidden, NotFound, ValidationError, VersionConflict
from modules.assessment.models import Grade, GradeRevision
from modules.assignments import commands as assignments
from modules.assignments.models import LatePolicyVersion
from modules.audit import queries as audit
from modules.audit.contracts import ObjectRef

pytestmark = pytest.mark.django_db

DEDUCTION = {"percent_per_day": 10, "max_penalty": 50}


@pytest.fixture(autouse=True)
def enabled(settings):
    settings.ASSESSMENT_ENABLED = True


def give(env, sub, score="8.50", reason="проверено вручную", who=None):
    return commands.grade_manually(who or env.teacher, sub.uuid, D(score), reason)


def failed_run(env, sub):
    published(env)
    run = commands.start_run(service(), sub.uuid)
    commands.record_failure(service(), run.uuid, "runner_unavailable")


def late_submission(env, mode, params):
    ref = assignments.set_late_policy(env.teacher, env.offering.uuid, env.assignment.uuid, mode, params, None)
    policy = LatePolicyVersion.objects.get(uuid=ref.uuid)
    return submission_of(env, late=True, policy=policy, due_at=DUE, accepted_at=DUE + timedelta(days=1, seconds=1))


# AC-010-03, 09
def test_a_teacher_gives_the_first_grade_after_a_technical_failure():
    env = attempt_setup()
    sub = submission_of(env)
    failed_run(env, sub)

    got = give(env, sub)

    assert (got.number, got.source, got.final_score, got.raw_score) == (1, "manual", D("8.50"), D("8.50"))
    rev = GradeRevision.objects.get(grade__submission=sub.uuid)
    assert (rev.run, rev.reason, rev.author) == (None, "проверено вручную", env.teacher.user_uuid)
    events = audit.events_for(ADMIN, ObjectRef("grade", got.uuid))
    assert [(e.action, e.reason) for e in events] == [("grade.given", "проверено вручную")]


def test_a_submission_that_was_never_checked_can_be_graded():
    env = attempt_setup()
    sub = submission_of(env)

    assert give(env, sub).final_score == D("8.50")


# AC-010-16, 17
@pytest.mark.parametrize(
    ("mode", "params", "final", "penalty"),
    [
        ("deduction", DEDUCTION, "7.20", "20"),
        ("cap", {"cap_percent": 70}, "7.00", "0"),
        ("manual", {}, "9.00", "0"),
    ],
)
def test_the_late_policy_of_the_submission_applies_to_a_manual_grade(mode, params, final, penalty):
    env = attempt_setup()
    sub = late_submission(env, mode, params)

    got = give(env, sub, "9")

    assert (got.raw_score, got.final_score, got.penalty_percent) == (D("9"), D(final), D(penalty))


def test_no_grade_is_given_while_a_check_is_waiting():
    env = attempt_setup()
    sub = submission_of(env)
    published(env)
    commands.start_run(service(), sub.uuid)

    with pytest.raises(Conflict):
        give(env, sub)

    assert not Grade.objects.exists()


# AC-010-14
def test_a_submission_that_has_a_grade_is_not_graded_again():
    env = attempt_setup()
    sub, grade = graded(env)

    with pytest.raises(VersionConflict):
        give(env, sub)

    assert GradeRevision.objects.filter(grade=grade).count() == 1


# AC-010-15
def test_a_later_automatic_result_does_not_replace_the_manual_grade():
    env = attempt_setup()
    sub = submission_of(env)
    failed_run(env, sub)
    give(env, sub)
    again = commands.start_run(env.teacher, sub.uuid)

    commands.record_result(service(), again.uuid, outcomes())

    grade = Grade.objects.get(submission=sub.uuid)
    assert (grade.current_revision, grade.revisions.count()) == (1, 2)


# AC-010-07
@pytest.mark.parametrize("reason", ["", "   ", None, "x" * 2001, "a\x00b"])
def test_a_first_grade_without_a_proper_reason_is_refused(reason):
    env = attempt_setup()
    sub = submission_of(env)

    with pytest.raises(ValidationError):
        give(env, sub, reason=reason)

    assert not Grade.objects.exists()


@pytest.mark.parametrize("score", ["-0.01", "10.01", "7.005", "NaN", "Infinity"])
def test_a_first_grade_outside_of_the_assignment_range_is_refused(score):
    env = attempt_setup()
    sub = submission_of(env)

    with pytest.raises(ValidationError):
        give(env, sub, score)

    assert not Grade.objects.exists()


def test_a_submission_without_an_enrollment_cannot_be_graded():
    env = attempt_setup()
    sub = submission_of(env, enrollment=False)

    with pytest.raises(Conflict):
        give(env, sub)


# AC-010-06, 08
@pytest.mark.parametrize("who", ["guest", "student", "stranger", "other_group", "admin", "no_mfa"])
def test_only_the_teacher_of_the_area_gives_the_grade(who):
    env = attempt_setup(count=2)
    sub = submission_of(env)
    other = next(g for g in env.offering.group_uuids if g != env.offering.group_uuids[0])
    people = {
        "guest": guest,
        "student": lambda: env.student,
        "stranger": lambda: make_teacher(make_offering()),
        "other_group": lambda: make_teacher(env.offering, other),
        "admin": lambda: actor("admin"),
        "no_mfa": lambda: actor("teacher", mfa=False, user=env.teacher.user_uuid),
    }

    with pytest.raises(Forbidden):
        give(env, sub, who=people[who]())

    assert not Grade.objects.exists()


def test_an_unknown_submission_is_not_found():
    env = attempt_setup()

    with pytest.raises(NotFound):
        commands.grade_manually(env.teacher, uuid4(), D("5"), "причина")


def test_a_grade_without_any_run_is_part_of_the_result():
    env = attempt_setup()
    sub = submission_of(env)
    assert queries.get_result(env.student, sub.uuid) is None

    give(env, sub)

    got = queries.get_result(env.student, sub.uuid)
    assert (got.run_number, got.status, got.criteria) == (None, None, ())
    assert got.grade.final_score == D("8.50")
