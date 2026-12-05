from uuid import uuid4

import pytest
from django.utils import timezone
from people import actor, guest, make_user

from modules.academic_structure import commands, queries
from modules.academic_structure.exceptions import Conflict, Forbidden, NotFound, ValidationError
from modules.academic_structure.models import Group, GroupMembership
from modules.audit import queries as audit
from modules.audit.contracts import ObjectRef

pytestmark = pytest.mark.django_db

ADMIN = actor("admin")


def make_group(code=None):
    return commands.create_group(ADMIN, code or uuid4().hex[:8], "Группа", 2026)


def actions(kind, uuid):
    return [e.action for e in audit.events_for(ADMIN, ObjectRef(kind, uuid))]


def test_admin_creates_group():
    group = make_group("АГ-101")

    assert (group.code, group.title, group.admission_year) == ("АГ-101", "Группа", 2026)
    assert actions("group", group.uuid) == ["group.created"]


@pytest.mark.parametrize("who", [actor(), actor("teacher"), actor("admin", mfa=False), guest()])
def test_only_admin_creates_group(who):
    with pytest.raises(Forbidden):
        commands.create_group(who, "АГ-102", "Группа", 2026)

    assert not Group.objects.exists()


@pytest.mark.parametrize(
    ("code", "title", "year"),
    [(" ", "Группа", 2026), ("АГ-103", "", 2026), ("x" * 51, "Группа", 2026), ("АГ-103", "Группа", 0)],
)
def test_invalid_group_is_rejected(code, title, year):
    with pytest.raises(ValidationError):
        commands.create_group(ADMIN, code, title, year)


def test_group_code_is_unique():
    make_group("АГ-104")

    with pytest.raises(Conflict):
        make_group("АГ-104")


def test_membership_is_added():
    teacher, student, group = actor("teacher"), make_user(), make_group()

    membership = commands.add_membership(teacher, student.uuid, group.uuid)

    assert (membership.user_uuid, membership.group_uuid) == (student.uuid, group.uuid)
    assert queries.current_group(teacher, student.uuid).uuid == group.uuid
    assert actions("group_membership", membership.uuid) == ["membership.added"]


# F-GRP-02
def test_same_group_returns_same_membership():
    teacher, student, group = actor("teacher"), make_user(), make_group()
    first = commands.add_membership(teacher, student.uuid, group.uuid)

    second = commands.add_membership(teacher, student.uuid, group.uuid)

    assert second == first
    assert GroupMembership.objects.count() == 1
    assert actions("group_membership", first.uuid) == ["membership.added"]


def test_other_group_needs_transfer():
    teacher, student = actor("teacher"), make_user()
    commands.add_membership(teacher, student.uuid, make_group().uuid)

    with pytest.raises(Conflict):
        commands.add_membership(teacher, student.uuid, make_group().uuid)

    assert GroupMembership.objects.count() == 1


# F-GRP-03
def test_closed_group_accepts_nobody():
    group = make_group()
    Group.objects.filter(uuid=group.uuid).update(closed_at=timezone.now())

    with pytest.raises(Conflict):
        commands.add_membership(ADMIN, make_user().uuid, group.uuid)

    assert not GroupMembership.objects.exists()


@pytest.mark.parametrize("known", ["user", "group"])
def test_membership_needs_existing_user_and_group(known):
    user = make_user().uuid if known == "user" else uuid4()
    group = make_group().uuid if known == "group" else uuid4()

    with pytest.raises(NotFound):
        commands.add_membership(ADMIN, user, group)


@pytest.mark.parametrize("who", [actor(), actor("content"), actor("teacher", mfa=False), guest()])
def test_only_staff_adds_membership(who):
    student, group = make_user(), make_group()

    with pytest.raises(Forbidden):
        commands.add_membership(who, student.uuid, group.uuid)

    assert not GroupMembership.objects.exists()


def test_current_group_is_visible_to_owner_and_staff():
    student = make_user()
    own = actor(user=student.uuid)

    assert queries.current_group(own, student.uuid) is None
    for stranger in (actor(), guest(), actor("teacher", mfa=False)):
        with pytest.raises(Forbidden):
            queries.current_group(stranger, student.uuid)


def test_groups_are_read_by_uuid():
    first, second = make_group(), make_group()

    found = queries.get_groups(actor(), [first.uuid, uuid4()])

    assert found == (first,)
    assert second not in found
    with pytest.raises(Forbidden):
        queries.get_groups(guest(), [first.uuid])
