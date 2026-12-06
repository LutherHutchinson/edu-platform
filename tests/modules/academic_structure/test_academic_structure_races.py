from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from django.db import connection
from people import actor, make_user

from modules.academic_structure import commands
from modules.academic_structure.exceptions import Conflict
from modules.academic_structure.models import GroupMembership

pytestmark = pytest.mark.usefixtures("committed")


# F-GRP-01
@pytest.mark.parametrize("attempt", range(3))
def test_concurrent_memberships_leave_one_active(attempt):
    admin, student = actor("admin"), make_user()
    groups = [commands.create_group(admin, f"R-{attempt}-{i}", "Группа", 2026) for i in range(2)]
    barrier = Barrier(2, timeout=10)

    def run(i):
        try:
            barrier.wait()
            commands.add_membership(admin, student.uuid, groups[i].uuid)
            return "ok"
        except Conflict:
            return "conflict"
        finally:
            connection.close()

    with ThreadPoolExecutor(2) as pool:
        outcomes = sorted(pool.map(run, range(2)))

    assert outcomes == ["conflict", "ok"]
    assert GroupMembership.objects.filter(ended_at=None).count() == 1


@pytest.mark.parametrize("attempt", range(3))
def test_concurrent_repeats_share_one_membership(attempt):
    admin, student = actor("admin"), make_user()
    group = commands.create_group(admin, f"S-{attempt}", "Группа", 2026)
    barrier = Barrier(2, timeout=10)

    def run(_):
        try:
            barrier.wait()
            return commands.add_membership(admin, student.uuid, group.uuid).uuid
        finally:
            connection.close()

    with ThreadPoolExecutor(2) as pool:
        first, second = pool.map(run, range(2))

    assert first == second
    assert GroupMembership.objects.count() == 1
