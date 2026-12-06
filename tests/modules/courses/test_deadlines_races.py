from datetime import timedelta
from uuid import uuid4

import pytest
from concurrency import together
from course_support import make_offering, make_teacher
from django.utils import timezone

from modules.courses import commands
from modules.courses.contracts import DeadlineScope
from modules.courses.exceptions import VersionConflict
from modules.courses.models import Deadline

pytestmark = pytest.mark.usefixtures("committed")


def attempt(teacher, scope, assignment, number, shift):
    def run():
        try:
            due = timezone.now() + timedelta(days=shift)
            return commands.set_deadline(teacher, scope, assignment, due, None, "правка", number).number
        except VersionConflict:
            return "conflict"

    return run


# F-DLN-08
@pytest.mark.parametrize("round_", range(3))
def test_two_edits_of_one_version_leave_one_new_version(round_):
    offering = make_offering()
    teacher = make_teacher(offering)
    scope, assignment = DeadlineScope(offering.uuid, offering.group_uuids[0], None), uuid4()
    commands.set_deadline(teacher, scope, assignment, timezone.now() + timedelta(days=1), None, "первый", None)
    shifts = iter([5, 6])

    outcomes = together(lambda: attempt(teacher, scope, assignment, 1, next(shifts))(), 2)

    assert sorted(map(str, outcomes)) == ["2", "conflict"]
    assert sorted(Deadline.objects.values_list("number", flat=True)) == [1, 2]


@pytest.mark.parametrize("round_", range(3))
def test_two_first_calls_leave_one_version(round_):
    offering = make_offering()
    teacher = make_teacher(offering)
    scope, assignment = DeadlineScope(offering.uuid, offering.group_uuids[0], None), uuid4()
    shifts = iter([5, 6])

    outcomes = together(lambda: attempt(teacher, scope, assignment, None, next(shifts))(), 2)

    assert sorted(map(str, outcomes)) == ["1", "conflict"]
    assert Deadline.objects.count() == 1
