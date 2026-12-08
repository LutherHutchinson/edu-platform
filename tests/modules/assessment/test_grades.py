from decimal import Decimal as D
from uuid import uuid4

import pytest
from assessment_support import graded, submission_of
from assignment_support import attempt_setup
from concurrency import together
from course_support import ADMIN, make_invite, make_offering, make_teacher
from django.db import ProgrammingError, connection, transaction
from people import actor, guest

from modules.assessment import commands, queries
from modules.assessment.exceptions import Forbidden, NotFound, ValidationError, VersionConflict
from modules.assessment.models import Grade, GradeRevision
from modules.audit import queries as audit
from modules.audit.contracts import ObjectRef
from modules.courses import commands as courses

pytestmark = pytest.mark.django_db


def revise(env, grade, score="8", reason="проверено вручную", number=1, who=None):
    return commands.revise_grade(who or env.teacher, grade.uuid, D(score), reason, number)


# AC-010-03
def test_a_teacher_corrects_the_grade_with_a_reason_and_the_previous_revision_stays():
    env = attempt_setup()
    sub, grade = graded(env, final="7.00", raw="9.00", penalty="22.222222")

    got = revise(env, grade, "8.50")

    assert (got.number, got.source, got.final_score) == (2, "manual", D("8.50"))
    assert (got.raw_score, got.penalty_percent) == (D("9.00"), D("22.222222"))
    revisions = list(GradeRevision.objects.filter(grade=grade).order_by("number"))
    assert [(r.number, r.source, r.final_score) for r in revisions] == [
        (1, "auto", D("7.00")),
        (2, "manual", D("8.50")),
    ]
    assert (revisions[1].reason, revisions[1].author) == ("проверено вручную", env.teacher.user_uuid)
    assert Grade.objects.get(uuid=grade.uuid).current_revision == 2


def test_the_correction_is_written_to_the_audit_log():
    env = attempt_setup()
    _, grade = graded(env)

    revise(env, grade)

    events = audit.events_for(ADMIN, ObjectRef("grade", grade.uuid))
    assert [e.action for e in events] == ["grade.revised"]
    assert events[0].reason == "проверено вручную"


# AC-010-06, 08
@pytest.mark.parametrize("who", ["student", "other_offering", "admin", "guest", "other_student"])
def test_only_the_teacher_of_the_area_corrects_a_grade(who):
    env = attempt_setup()
    _, grade = graded(env)
    people = {
        "student": env.student,
        "other_offering": make_teacher(make_offering()),
        "admin": actor("admin"),
        "guest": guest(),
        "other_student": actor(user=uuid4()),
    }

    with pytest.raises(Forbidden):
        revise(env, grade, who=people[who])

    assert GradeRevision.objects.filter(grade=grade).count() == 1


def test_a_teacher_of_another_offering_of_the_same_student_is_refused():
    env = attempt_setup()
    _, grade = graded(env)
    other = make_offering(group_ids=list(env.offering.group_uuids))
    stranger = make_teacher(other)
    request = courses.request_join(env.student, make_invite(other, stranger, group=0).code)
    courses.approve_join(stranger, [request.uuid])

    with pytest.raises(Forbidden):
        revise(env, grade, who=stranger)


def test_an_unknown_grade_is_not_found():
    env = attempt_setup()

    with pytest.raises(NotFound):
        commands.revise_grade(env.teacher, uuid4(), D("5"), "причина", 1)


# AC-010-07
@pytest.mark.parametrize("reason", ["", "   ", None, 5, "x" * 2001, "a\x00b"])
def test_a_correction_without_a_proper_reason_is_refused(reason):
    env = attempt_setup()
    _, grade = graded(env)

    with pytest.raises(ValidationError):
        revise(env, grade, reason=reason)

    assert GradeRevision.objects.filter(grade=grade).count() == 1


@pytest.mark.parametrize("score", ["-0.01", "10.01", "7.005", "NaN", "Infinity"])
def test_the_score_must_be_between_zero_and_the_maximum_with_two_places(score):
    env = attempt_setup()
    _, grade = graded(env)

    with pytest.raises(ValidationError):
        revise(env, grade, score)


@pytest.mark.parametrize("score", [7, 7.5, "7.5", None])
def test_the_score_must_be_a_decimal(score):
    env = attempt_setup()
    _, grade = graded(env)

    with pytest.raises(ValidationError):
        commands.revise_grade(env.teacher, grade.uuid, score, "причина", 1)


def test_the_maximum_and_zero_are_allowed():
    env = attempt_setup()
    _, grade = graded(env)

    assert revise(env, grade, "10").final_score == D("10")
    assert revise(env, grade, "0", number=2).final_score == D("0")


# AC-010-14
def test_a_stale_expected_number_is_a_version_conflict():
    env = attempt_setup()
    _, grade = graded(env)
    revise(env, grade)

    with pytest.raises(VersionConflict):
        revise(env, grade, "9", number=1)

    assert GradeRevision.objects.filter(grade=grade).count() == 2


def test_two_teachers_correcting_the_same_revision_get_one_revision_and_one_conflict():
    env = attempt_setup()
    _, grade = graded(env)

    def attempt():
        try:
            return revise(env, grade, "9")
        except VersionConflict as err:
            return err

    results = together(attempt)

    assert sorted(type(r).__name__ for r in results) == ["GradeRef", "VersionConflict"]
    assert GradeRevision.objects.filter(grade=grade).count() == 2


# AC-010-03: ревизии только добавляются
@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE assessment_graderevision SET final_score = 1",
        "DELETE FROM assessment_graderevision",
        "TRUNCATE assessment_graderevision",
    ],
)
def test_revisions_cannot_be_changed_or_deleted(statement):
    env = attempt_setup()
    graded(env)

    with pytest.raises(ProgrammingError), transaction.atomic(), connection.cursor() as cur:
        cur.execute("SET CONSTRAINTS ALL IMMEDIATE")
        cur.execute(statement)

    assert GradeRevision.objects.count() == 1


# AC-010-21
def test_the_counted_grade_is_the_best_current_final_score_not_the_latest_attempt():
    env = attempt_setup()
    graded(env, final="75.00", raw="75.00")
    graded(env, final="72.00", raw="90.00", penalty="20", late=True)

    got = queries.counted_grade(env.student, _enrollment(env), env.assignment.uuid)

    assert got.final_score == D("75.00")


def test_a_manual_revision_changes_the_counted_grade():
    env = attempt_setup()
    graded(env, final="5.00")
    _, second = graded(env, final="3.00")

    revise(env, second, "9", number=1)

    got = queries.counted_grade(env.teacher, _enrollment(env), env.assignment.uuid)
    assert (got.final_score, got.number) == (D("9"), 2)


def test_the_counted_grade_is_visible_to_the_owner_and_the_teacher_only():
    env = attempt_setup()
    graded(env, final="5.00")
    enrollment = _enrollment(env)

    assert queries.counted_grade(env.student, enrollment, env.assignment.uuid).final_score == D("5.00")
    assert queries.counted_grade(env.teacher, enrollment, env.assignment.uuid).final_score == D("5.00")
    for stranger in (guest(), actor(user=uuid4()), make_teacher(make_offering()), actor("admin")):
        assert queries.counted_grade(stranger, enrollment, env.assignment.uuid) is None


def test_no_grades_means_no_counted_grade():
    env = attempt_setup()
    submission_of(env)

    assert queries.counted_grade(env.student, _enrollment(env), env.assignment.uuid) is None


def _enrollment(env):
    from assessment_support import env_enrollment

    return env_enrollment(env)
