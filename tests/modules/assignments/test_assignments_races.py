from decimal import Decimal

import pytest
from assignment_support import content, new_assignment
from concurrency import together
from env_support import make_template

from modules.assignments import commands
from modules.assignments.models import Assignment, AssignmentVersion

pytestmark = pytest.mark.usefixtures("committed")


# F-ASG-06
@pytest.mark.parametrize("round_", range(3))
def test_two_simultaneous_publications_get_two_numbers(round_):
    who, tpl = content(), make_template()
    assignment = new_assignment(who)

    numbers = together(
        lambda: (
            commands.publish_version(who, assignment.uuid, "Условие", "postgresql", tpl.uuid, Decimal("10"), 3).number
        ),
        2,
    )

    assert sorted(numbers) == [1, 2]
    assert sorted(AssignmentVersion.objects.values_list("number", flat=True)) == [1, 2]
    assert Assignment.objects.get().current_version == 2
