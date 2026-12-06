from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from django.db import connection
from people import actor, make_user

from modules.academic_structure import commands
from modules.academic_structure.exceptions import VersionConflict
from modules.academic_structure.models import GroupMembership, StudentTransfer

pytestmark = pytest.mark.usefixtures("committed")


# F-TRF-09
@pytest.mark.parametrize("attempt", range(3))
def test_concurrent_transfers_apply_one(attempt):
    admin, student = actor("admin"), make_user()
    officer = actor("transfer_officer", user=make_user().uuid)
    groups = [commands.create_group(admin, f"T-{attempt}-{i}", "Группа", 2026) for i in range(3)]
    membership = commands.add_membership(admin, student.uuid, groups[0].uuid)
    barrier = Barrier(2, timeout=10)

    def run(target):
        try:
            barrier.wait()
            commands.transfer(officer, student.uuid, target.uuid, "причина", membership.version)
            return "ok"
        except VersionConflict:
            return "conflict"
        finally:
            connection.close()

    with ThreadPoolExecutor(2) as pool:
        outcomes = sorted(pool.map(run, groups[1:]))

    assert outcomes == ["conflict", "ok"]
    assert GroupMembership.objects.filter(user_id=student.uuid, ended_at=None).count() == 1
    assert StudentTransfer.objects.count() == 1


@pytest.mark.parametrize("attempt", range(3))
def test_opposite_transfers_do_not_deadlock(attempt):
    admin = actor("admin")
    officer = actor("transfer_officer", user=make_user().uuid)
    first = commands.create_group(admin, f"O-{attempt}-1", "Группа", 2026)
    second = commands.create_group(admin, f"O-{attempt}-2", "Группа", 2026)
    moves = []
    for source, target in ((first, second), (second, first)):
        student = make_user()
        membership = commands.add_membership(admin, student.uuid, source.uuid)
        moves.append((student.uuid, target.uuid, membership.version))
    barrier = Barrier(2, timeout=10)

    def run(args):
        try:
            barrier.wait()
            commands.transfer(officer, args[0], args[1], "причина", args[2])
            return "ok"
        finally:
            connection.close()

    with ThreadPoolExecutor(2) as pool:
        outcomes = list(pool.map(run, moves))

    assert outcomes == ["ok", "ok"]
    assert StudentTransfer.objects.count() == 2
