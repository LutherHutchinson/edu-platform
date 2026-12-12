from decimal import Decimal as D
from itertools import count

import pytest
from assessment_support import graded, outcomes, published, service, submission_of
from assignment_support import attempt_setup
from concurrency import together

from modules.assessment import commands
from modules.assessment.exceptions import Conflict, VersionConflict
from modules.assessment.models import Grade, GradeRevision

pytestmark = pytest.mark.usefixtures("committed")


# AC-010-14
def test_two_teachers_correcting_the_same_revision_get_one_revision_and_one_conflict():
    env = attempt_setup()
    _, grade = graded(env)

    def attempt():
        try:
            return commands.revise_grade(env.teacher, grade.uuid, D("9"), "проверено вручную", 1)
        except VersionConflict as err:
            return err

    results = together(attempt)

    assert sorted(type(r).__name__ for r in results) == ["GradeRef", "VersionConflict"]
    assert GradeRevision.objects.filter(grade=grade).count() == 2


def test_two_teachers_giving_the_first_grade_get_one_grade_and_one_conflict():
    env = attempt_setup()
    sub = submission_of(env)

    def attempt():
        try:
            return commands.grade_manually(env.teacher, sub.uuid, D("9"), "проверено вручную")
        except VersionConflict as err:
            return err

    results = together(attempt)

    assert sorted(type(r).__name__ for r in results) == ["GradeRef", "VersionConflict"]
    assert GradeRevision.objects.count() == 1


@pytest.mark.parametrize("round_", range(5))
def test_a_manual_grade_racing_with_an_automatic_result_stays_current_if_it_was_accepted(round_, settings):
    settings.ASSESSMENT_ENABLED = True
    env = attempt_setup()
    sub = submission_of(env)
    published(env)
    first = commands.start_run(service(), sub.uuid)
    commands.record_failure(service(), first.uuid, "runner_unavailable")
    turn = count()

    def attempt():
        if next(turn):
            run = commands.start_run(env.teacher, sub.uuid)
            commands.record_result(service(), run.uuid, outcomes())
            return "auto"
        try:
            commands.grade_manually(env.teacher, sub.uuid, D("9"), "проверено вручную")
        except Conflict:
            return "refused"
        return "manual"

    results = together(attempt)

    grade = Grade.objects.get(submission=sub.uuid)
    current = grade.revisions.get(number=grade.current_revision)
    assert current.source == ("manual" if "manual" in results else "auto")
