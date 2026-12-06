from uuid import uuid4

import pytest
from django.utils import timezone
from people import actor, guest, make_user

from modules.academic_structure import commands, queries
from modules.academic_structure.exceptions import Conflict, Forbidden, NotFound, ValidationError, VersionConflict
from modules.academic_structure.models import Group, GroupMembership, StudentTransfer
from modules.audit import queries as audit
from modules.audit.contracts import ObjectRef

pytestmark = pytest.mark.django_db

ADMIN = actor("admin")


@pytest.fixture
def officer():
    # автор перевода пишется в таблицу с внешним ключом, поэтому пользователь настоящий
    return actor("transfer_officer", user=make_user().uuid)


def make_group():
    return commands.create_group(ADMIN, uuid4().hex[:8], "Группа", 2026)


def placed(group=None):
    """Студент уже состоит в группе; возвращает студента, группу и членство."""
    student, group = make_user(), group or make_group()
    return student, group, commands.add_membership(ADMIN, student.uuid, group.uuid)


def move(who, student, group, membership, reason="Переход на другую программу"):
    return commands.transfer(who, student.uuid, group.uuid, reason, membership.version)


def actions(uuid):
    return [e.action for e in audit.events_for(ADMIN, ObjectRef("student_transfer", uuid))]


# F-TRF-01
def test_officer_moves_student_between_groups(officer):
    student, first, membership = placed()
    second = make_group()

    new = move(officer, student, second, membership)

    assert (new.user_uuid, new.group_uuid, new.version) == (student.uuid, second.uuid, 2)
    assert GroupMembership.objects.get(uuid=membership.uuid).ended_at is not None
    assert GroupMembership.objects.filter(user_id=student.uuid, ended_at=None).count() == 1
    record = StudentTransfer.objects.get()
    assert (record.from_group.uuid, record.to_group.uuid) == (first.uuid, second.uuid)
    assert (record.performed_by_id, record.reason) == (officer.user_uuid, "Переход на другую программу")
    assert actions(record.uuid) == ["student.transferred"]


# F-TRF-02
def test_admin_with_mfa_moves_student():
    student, _, membership = placed()

    admin = actor("admin", user=make_user().uuid)

    new = move(admin, student, make_group(), membership)

    assert queries.current_group(ADMIN, student.uuid).uuid == new.group_uuid


# F-TRF-03
@pytest.mark.parametrize(
    "who",
    [
        actor(),
        actor("teacher"),
        actor("content"),
        actor("transfer_officer", mfa=False),
        actor("admin", mfa=False),
        guest(),
    ],
)
def test_only_officer_or_admin_with_mfa_moves(who):
    student, first, membership = placed()

    with pytest.raises(Forbidden):
        move(who, student, make_group(), membership)

    assert queries.current_group(ADMIN, student.uuid).uuid == first.uuid
    assert not StudentTransfer.objects.exists()


# F-TRF-04
def test_unknown_group_is_not_found(officer):
    student, _, membership = placed()

    with pytest.raises(NotFound):
        commands.transfer(officer, student.uuid, uuid4(), "причина", membership.version)

    assert not StudentTransfer.objects.exists()


def test_closed_group_is_conflict(officer):
    student, first, membership = placed()
    closed = make_group()
    Group.objects.filter(uuid=closed.uuid).update(closed_at=timezone.now())

    with pytest.raises(Conflict):
        move(officer, student, closed, membership)

    assert queries.current_group(ADMIN, student.uuid).uuid == first.uuid
    assert not StudentTransfer.objects.exists()


# F-TRF-05
def test_move_to_current_group_changes_nothing(officer):
    student, group, membership = placed()

    again = commands.transfer(officer, student.uuid, group.uuid, "причина", 99)

    assert again == membership
    assert not StudentTransfer.objects.exists()
    assert GroupMembership.objects.count() == 1


# F-TRF-06
@pytest.mark.parametrize("reason", ["", "   ", "x" * 501, None, "a\x00b"])
def test_reason_is_required_and_bounded(reason, officer):
    student, _, membership = placed()

    with pytest.raises(ValidationError):
        commands.transfer(officer, student.uuid, make_group().uuid, reason, membership.version)

    assert not StudentTransfer.objects.exists()


# F-TRF-07
@pytest.mark.parametrize("known", [True, False])
def test_student_without_group_or_unknown_is_not_found(known, officer):
    user = make_user().uuid if known else uuid4()

    with pytest.raises(NotFound):
        commands.transfer(officer, user, make_group().uuid, "причина", 1)

    assert not StudentTransfer.objects.exists()


# F-TRF-08
@pytest.mark.parametrize("version", [None, 0, 2, True])
def test_stale_version_is_conflict(version, officer):
    student, first, membership = placed()

    with pytest.raises(VersionConflict):
        commands.transfer(officer, student.uuid, make_group().uuid, "причина", version)

    assert queries.current_group(ADMIN, student.uuid).uuid == first.uuid
    assert GroupMembership.objects.get(uuid=membership.uuid).version == 1
    assert not StudentTransfer.objects.exists()


def test_version_of_new_membership_is_known_to_officer(officer):
    student, _, membership = placed()
    second, third = make_group(), make_group()

    first_move = move(officer, student, second, membership)
    current = queries.current_membership(officer, student.uuid)
    second_move = move(officer, student, third, current)

    assert current == first_move
    assert second_move.group_uuid == third.uuid
    assert StudentTransfer.objects.count() == 2


# F-TRF-10
def test_failed_audit_leaves_old_membership(monkeypatch, officer):
    student, first, membership = placed()

    def broken(*args, **kwargs):
        raise RuntimeError("audit is down")

    monkeypatch.setattr(commands.audit, "record", broken)

    with pytest.raises(RuntimeError):
        move(officer, student, make_group(), membership)

    assert queries.current_group(ADMIN, student.uuid).uuid == first.uuid
    assert GroupMembership.objects.filter(ended_at=None).count() == 1
    assert not StudentTransfer.objects.exists()


# F-TRF-13
def test_history_lists_transfers_in_order(officer):
    student, first, membership = placed()
    second, third = make_group(), make_group()
    move(officer, student, second, membership, reason="Первая причина")
    move(officer, student, third, queries.current_membership(officer, student.uuid), reason="Вторая причина")

    history = queries.transfer_history(officer, student.uuid)

    assert [(r.from_group_uuid, r.to_group_uuid, r.reason) for r in history] == [
        (first.uuid, second.uuid, "Первая причина"),
        (second.uuid, third.uuid, "Вторая причина"),
    ]
    assert all(r.user_uuid == student.uuid and r.performed_by_uuid == officer.user_uuid for r in history)
    assert history[0].created_at <= history[1].created_at


def test_history_of_student_without_transfers_is_empty():
    student, _, _ = placed()

    assert queries.transfer_history(actor("teacher"), student.uuid) == ()
    assert queries.transfer_history(ADMIN, uuid4()) == ()


# F-TRF-15
@pytest.mark.parametrize("who", [actor(), actor("content"), actor("teacher", mfa=False), guest()])
@pytest.mark.parametrize("read", ["transfer_history", "current_membership"])
def test_only_staff_reads_history_and_membership(who, read):
    student, _, _ = placed()

    with pytest.raises(Forbidden):
        getattr(queries, read)(who, student.uuid)


def test_version_read_before_another_transfer_is_stale(officer):
    student, first, membership = placed()
    second, third = make_group(), make_group()
    other = actor("transfer_officer", user=make_user().uuid)
    move(other, student, second, membership)

    with pytest.raises(VersionConflict):
        move(officer, student, third, membership)

    assert queries.current_group(ADMIN, student.uuid).uuid == second.uuid
    assert StudentTransfer.objects.count() == 1
