from datetime import date
from uuid import uuid4

import pytest
from course_support import interval, make_offering, make_student, make_teacher, tomorrow
from django.db import ProgrammingError, connection, transaction
from people import actor, make_user

from modules.academic_structure import commands as groups
from modules.courses import commands
from modules.courses.contracts import DeadlineScope, Target
from modules.courses.models import (
    AvailabilityRule,
    CourseDefinition,
    CourseOffering,
    CourseRelease,
    CourseTeacherAssignment,
    Deadline,
    Enrollment,
    InviteCode,
    JoinRequest,
    OfferingGroup,
)

pytestmark = pytest.mark.django_db


def test_application_role_writes_but_never_deletes():
    admin, teacher = actor("admin"), make_user()
    with connection.cursor() as cur:
        cur.execute("SET LOCAL ROLE edu_app")

    group = groups.create_group(admin, "G-2", "Группа", 2026)
    course = commands.create_course(admin, "G-2", "Курс")
    release = commands.create_release(admin, course.uuid)
    offering = commands.create_offering(admin, release.uuid, "Поток", date(2026, 9, 1), date(2027, 6, 30), [group.uuid])
    commands.assign_teacher(admin, offering.uuid, teacher.uuid, None)

    for model in (CourseTeacherAssignment, OfferingGroup, CourseOffering, CourseRelease, CourseDefinition):
        with pytest.raises(ProgrammingError, match="permission denied"), transaction.atomic():
            with connection.cursor() as cur:
                cur.execute(f"DELETE FROM {model._meta.db_table}")


def test_application_role_handles_invites():
    offering = make_offering()
    teacher, student = make_teacher(offering), make_student()
    with connection.cursor() as cur:
        cur.execute("SET LOCAL ROLE edu_app")

    invite = commands.create_invite(teacher, offering.uuid, offering.group_uuids[0], tomorrow(), 1)
    commands.request_join(student, invite.code)
    commands.disable_invite(teacher, invite.uuid)

    for model in (JoinRequest, Enrollment, InviteCode):
        with pytest.raises(ProgrammingError, match="permission denied"), transaction.atomic():
            with connection.cursor() as cur:
                cur.execute(f"DELETE FROM {model._meta.db_table}")


def test_application_role_sets_availability_but_never_deletes():
    offering = make_offering()
    teacher = make_teacher(offering)
    with connection.cursor() as cur:
        cur.execute("SET LOCAL ROLE edu_app")

    target = Target("resource", uuid4())
    rule = commands.set_availability(teacher, offering.uuid, offering.group_uuids[0], target, *interval(), None)
    commands.set_availability(teacher, offering.uuid, offering.group_uuids[0], target, *interval(48), rule.version)

    with pytest.raises(ProgrammingError, match="permission denied"), transaction.atomic():
        with connection.cursor() as cur:
            cur.execute(f"DELETE FROM {AvailabilityRule._meta.db_table}")


def test_transfer_records_are_never_changed_or_deleted():
    admin, student = actor("admin", user=make_user().uuid), make_user()
    first, second = (
        groups.create_group(admin, "TR-1", "Группа", 2026),
        groups.create_group(admin, "TR-2", "Группа", 2026),
    )
    membership = groups.add_membership(admin, student.uuid, first.uuid)
    with connection.cursor() as cur:
        cur.execute("SET LOCAL ROLE edu_app")

    groups.transfer(admin, student.uuid, second.uuid, "причина", membership.version)

    for sql in (
        "DELETE FROM academic_structure_studenttransfer",
        "UPDATE academic_structure_studenttransfer SET reason = ''",
    ):
        with pytest.raises(ProgrammingError, match="permission denied"), transaction.atomic():
            with connection.cursor() as cur:
                cur.execute(sql)


# F-DLN-09
def test_application_role_adds_deadline_versions_but_never_changes_or_deletes_them():
    offering = make_offering()
    teacher = make_teacher(offering)
    scope = DeadlineScope(offering.uuid, offering.group_uuids[0], None)
    with connection.cursor() as cur:
        cur.execute("SET LOCAL ROLE edu_app")

    first = commands.set_deadline(teacher, scope, uuid4(), tomorrow(), None, "срок", None)
    commands.set_deadline(
        teacher, scope, Deadline.objects.get().assignment_uuid, tomorrow(), None, "сдвиг", first.number
    )

    for statement in ("DELETE FROM courses_deadline", "UPDATE courses_deadline SET due_at = now()"):
        with pytest.raises(ProgrammingError, match="permission denied"), transaction.atomic():
            with connection.cursor() as cur:
                cur.execute(statement)
