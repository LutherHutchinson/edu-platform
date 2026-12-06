from datetime import date
from uuid import uuid4

import pytest
from people import actor, guest, make_user

from modules.academic_structure import commands as groups
from modules.audit import queries as audit
from modules.audit.contracts import ObjectRef
from modules.courses import commands
from modules.courses.exceptions import Conflict, Forbidden, NotFound, ValidationError
from modules.courses.models import (
    CourseDefinition,
    CourseOffering,
    CourseRelease,
    CourseTeacherAssignment,
    OfferingGroup,
)

pytestmark = pytest.mark.django_db

ADMIN = actor("admin")
STARTS, ENDS = date(2026, 9, 1), date(2027, 6, 30)


def make_group():
    return groups.create_group(ADMIN, uuid4().hex[:8], "Группа", 2026)


def make_release(code=None):
    course = commands.create_course(ADMIN, code or uuid4().hex[:8], "Курс")
    return commands.create_release(ADMIN, course.uuid)


def make_offering(*group_uuids):
    group_uuids = list(group_uuids) or [make_group().uuid]
    return commands.create_offering(ADMIN, make_release().uuid, "Поток", STARTS, ENDS, group_uuids)


def actions(kind, uuid):
    return [e.action for e in audit.events_for(ADMIN, ObjectRef(kind, uuid))]


# F-CRS-01
def test_admin_builds_offering_with_teacher():
    group, teacher = make_group(), make_user()
    course = commands.create_course(ADMIN, "DB-APK", "Хранение данных")
    release = commands.create_release(ADMIN, course.uuid)
    offering = commands.create_offering(ADMIN, release.uuid, "Поток 2026", STARTS, ENDS, [group.uuid])

    assignment = commands.assign_teacher(ADMIN, offering.uuid, teacher.uuid, group.uuid)

    row = CourseRelease.objects.get(uuid=release.uuid)
    assert (row.number, row.rules, row.published_at) == (1, {}, None)
    assert (offering.status, offering.group_uuids) == ("active", (group.uuid,))
    assert (assignment.offering_uuid, assignment.user_uuid, assignment.group_uuid) == (
        offering.uuid,
        teacher.uuid,
        group.uuid,
    )
    assert actions("course", course.uuid) == ["course.created"]
    assert actions("course_release", release.uuid) == ["course_release.created"]
    assert actions("course_offering", offering.uuid) == ["course_offering.created"]
    assert actions("course_teacher_assignment", assignment.uuid) == ["teacher.assigned"]


def test_releases_are_numbered_per_course():
    first = make_release()

    second = commands.create_release(ADMIN, first.course_uuid)

    assert (first.number, second.number, make_release().number) == (1, 2, 1)


# F-CRS-02
@pytest.mark.parametrize("who", [actor(), actor("teacher"), actor("admin", mfa=False), guest()])
@pytest.mark.parametrize(
    "call",
    [
        lambda who: commands.create_course(who, "X", "Курс"),
        lambda who: commands.create_release(who, uuid4()),
        lambda who: commands.create_offering(who, uuid4(), "Поток", STARTS, ENDS, [uuid4()]),
        lambda who: commands.assign_teacher(who, uuid4(), uuid4(), None),
    ],
    ids=["course", "release", "offering", "teacher"],
)
def test_setup_needs_admin(who, call):
    with pytest.raises(Forbidden):
        call(who)

    assert not CourseDefinition.objects.exists()


# F-CRS-03
def test_course_code_is_unique():
    commands.create_course(ADMIN, "DB-APK", "Курс")

    with pytest.raises(Conflict):
        commands.create_course(ADMIN, "DB-APK", "Другой")

    assert CourseDefinition.objects.count() == 1


@pytest.mark.parametrize(("code", "title"), [(" ", "Курс"), ("X", ""), ("x" * 51, "Курс"), ("X", "a\x00b")])
def test_invalid_course_is_rejected(code, title):
    with pytest.raises(ValidationError):
        commands.create_course(ADMIN, code, title)


# F-CRS-04
@pytest.mark.parametrize(
    ("starts", "ends", "count"),
    [(ENDS, STARTS, 1), (STARTS, ENDS, 0), (None, ENDS, 1), (STARTS, "2027-06-30", 1)],
)
def test_invalid_offering_is_rejected(starts, ends, count):
    release, group = make_release(), make_group()

    with pytest.raises(ValidationError):
        commands.create_offering(ADMIN, release.uuid, "Поток", starts, ends, [group.uuid][:count])

    assert not CourseOffering.objects.exists()


@pytest.mark.parametrize("known", ["release", "group"])
def test_offering_needs_existing_release_and_groups(known):
    release = make_release().uuid if known == "release" else uuid4()
    group = make_group().uuid if known == "group" else uuid4()

    with pytest.raises(NotFound):
        commands.create_offering(ADMIN, release, "Поток", STARTS, ENDS, [group])

    assert not CourseOffering.objects.exists()


def test_repeated_group_is_linked_once():
    group = make_group()

    offering = make_offering(group.uuid, group.uuid)

    assert offering.group_uuids == (group.uuid,)
    assert OfferingGroup.objects.count() == 1


def test_release_needs_existing_course():
    with pytest.raises(NotFound):
        commands.create_release(ADMIN, uuid4())


# F-CRS-04
def test_teacher_group_must_belong_to_offering():
    offering, teacher = make_offering(), make_user()

    with pytest.raises(ValidationError):
        commands.assign_teacher(ADMIN, offering.uuid, teacher.uuid, make_group().uuid)

    assert not CourseTeacherAssignment.objects.exists()


@pytest.mark.parametrize("known", ["offering", "user"])
def test_assignment_needs_existing_offering_and_user(known):
    offering = make_offering().uuid if known == "offering" else uuid4()
    user = make_user().uuid if known == "user" else uuid4()

    with pytest.raises(NotFound):
        commands.assign_teacher(ADMIN, offering, user, None)


@pytest.mark.parametrize("whole", [True, False])
def test_same_assignment_is_not_repeated(whole):
    offering, teacher = make_offering(), make_user()
    group = None if whole else offering.group_uuids[0]
    commands.assign_teacher(ADMIN, offering.uuid, teacher.uuid, group)

    with pytest.raises(Conflict):
        commands.assign_teacher(ADMIN, offering.uuid, teacher.uuid, group)

    assert CourseTeacherAssignment.objects.count() == 1
