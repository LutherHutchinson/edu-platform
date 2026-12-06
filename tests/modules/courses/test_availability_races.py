from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import pytest
from course_support import interval, make_offering, make_teacher
from django.db import connection

from modules.courses import commands
from modules.courses.contracts import Target
from modules.courses.exceptions import VersionConflict
from modules.courses.models import AvailabilityRule

pytestmark = pytest.mark.usefixtures("committed")


# F-AVL-07
@pytest.mark.parametrize("attempt", range(3))
def test_concurrent_changes_with_one_version(attempt):
    offering = make_offering()
    teacher = make_teacher(offering)
    group, target = offering.group_uuids[0], Target("resource", uuid4())
    first = commands.set_availability(teacher, offering.uuid, group, target, *interval(), None)
    barrier = Barrier(2, timeout=10)

    def run(shift):
        try:
            barrier.wait()
            commands.set_availability(teacher, offering.uuid, group, target, *interval(start=shift), first.version)
            return "ok"
        except VersionConflict:
            return "conflict"
        finally:
            connection.close()

    with ThreadPoolExecutor(2) as pool:
        outcomes = sorted(pool.map(run, [10, 20]))

    assert outcomes == ["conflict", "ok"]
    assert AvailabilityRule.objects.get().version == 2


@pytest.mark.parametrize("attempt", range(3))
def test_concurrent_first_calls_leave_one_rule(attempt):
    offering = make_offering()
    teacher = make_teacher(offering)
    group, target = offering.group_uuids[0], Target("resource", uuid4())
    barrier = Barrier(2, timeout=10)

    def run(shift):
        try:
            barrier.wait()
            commands.set_availability(teacher, offering.uuid, group, target, *interval(start=shift), None)
            return "ok"
        except VersionConflict:
            return "conflict"
        finally:
            connection.close()

    with ThreadPoolExecutor(2) as pool:
        outcomes = sorted(pool.map(run, [10, 20]))

    assert outcomes == ["conflict", "ok"]
    assert AvailabilityRule.objects.count() == 1
