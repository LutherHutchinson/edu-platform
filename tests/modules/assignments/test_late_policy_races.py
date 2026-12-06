import pytest
from assignment_support import make_course, new_assignment
from concurrency import together
from course_support import make_offering, make_teacher

from modules.assignments import commands
from modules.assignments.exceptions import VersionConflict
from modules.assignments.models import LatePolicyVersion

pytestmark = pytest.mark.usefixtures("committed")


# F-ASG-13
@pytest.mark.parametrize("round_", range(3))
def test_two_simultaneous_edits_apply_once(round_):
    course = make_course()
    offering = make_offering(course=course)
    teacher, assignment = make_teacher(offering), new_assignment(course=course)
    commands.set_late_policy(teacher, offering.uuid, assignment.uuid, "manual", {}, None)

    def edit():
        try:
            return commands.set_late_policy(teacher, offering.uuid, assignment.uuid, "cap", {"cap_percent": 50}, 1)
        except VersionConflict:
            return None

    results = together(edit, 2)

    assert sorted(r is None for r in results) == [False, True]
    assert sorted(LatePolicyVersion.objects.values_list("number", flat=True)) == [1, 2]
