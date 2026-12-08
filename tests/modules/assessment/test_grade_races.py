from decimal import Decimal as D

import pytest
from assessment_support import graded
from assignment_support import attempt_setup
from concurrency import together

from modules.assessment import commands
from modules.assessment.exceptions import VersionConflict
from modules.assessment.models import GradeRevision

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
