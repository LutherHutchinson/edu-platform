from concurrent.futures import ThreadPoolExecutor
from datetime import date
from threading import Barrier

import pytest
from django.db import connection
from people import actor, make_user

from modules.academic_structure import commands as groups
from modules.courses import commands
from modules.courses.exceptions import Conflict
from modules.courses.models import CourseTeacherAssignment

pytestmark = pytest.mark.usefixtures("committed")

ADMIN = actor("admin")


def race(call):
    barrier = Barrier(2, timeout=10)

    def run(_):
        try:
            barrier.wait()
            return call()
        except Conflict:
            return "conflict"
        finally:
            connection.close()

    with ThreadPoolExecutor(2) as pool:
        return list(pool.map(run, range(2)))


# F-CRS-05
@pytest.mark.parametrize("attempt", range(3))
def test_concurrent_assignments_leave_one(attempt):
    group = groups.create_group(ADMIN, f"C-{attempt}", "Группа", 2026)
    course = commands.create_course(ADMIN, f"C-{attempt}", "Курс")
    release = commands.create_release(ADMIN, course.uuid)
    offering = commands.create_offering(ADMIN, release.uuid, "Поток", date(2026, 9, 1), date(2027, 6, 30), [group.uuid])
    teacher = make_user()

    outcomes = race(lambda: commands.assign_teacher(ADMIN, offering.uuid, teacher.uuid, None))

    assert sorted(o if isinstance(o, str) else "ok" for o in outcomes) == ["conflict", "ok"]
    assert CourseTeacherAssignment.objects.filter(ended_at=None).count() == 1


@pytest.mark.parametrize("attempt", range(3))
def test_concurrent_releases_get_different_numbers(attempt):
    course = commands.create_course(ADMIN, f"N-{attempt}", "Курс")

    outcomes = race(lambda: commands.create_release(ADMIN, course.uuid).number)

    assert sorted(outcomes) == [1, 2]
