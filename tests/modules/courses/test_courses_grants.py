from datetime import date

import pytest
from django.db import ProgrammingError, connection, transaction
from modules.courses import commands
from modules.courses.models import (
    CourseDefinition,
    CourseOffering,
    CourseRelease,
    CourseTeacherAssignment,
    OfferingGroup,
)
from people import actor, make_user

from modules.academic_structure import commands as groups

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
