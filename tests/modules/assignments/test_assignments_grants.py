import pytest
from assignment_support import content, make_course, new_assignment, publish
from course_support import make_offering, make_teacher
from django.db import ProgrammingError, connection, transaction
from env_support import make_template

from modules.assignments import commands

pytestmark = pytest.mark.django_db


# F-ASG-07
def test_application_role_writes_versions_but_never_changes_or_deletes_them():
    who = content()
    template = make_template()
    with connection.cursor() as cur:
        cur.execute("SET LOCAL ROLE edu_app")

    assignment = new_assignment(who)
    publish(who, assignment, template)
    publish(who, assignment, template)

    for statement in (
        "UPDATE assignments_assignmentversion SET statement = 'x'",
        "UPDATE assignments_assignment SET slug = 'x'",
        "UPDATE assignments_assignment SET series_position = 5",
        "UPDATE assignments_assignmentseries SET title = 'x'",
        "DELETE FROM assignments_assignmentversion",
        "DELETE FROM assignments_assignment",
        "DELETE FROM assignments_assignmentseries",
    ):
        with pytest.raises(ProgrammingError, match="permission denied"), transaction.atomic():
            with connection.cursor() as cur:
                cur.execute(statement)


def test_application_role_appends_late_policy_but_never_changes_it():
    course = make_course()
    offering = make_offering(course=course)
    teacher, assignment = make_teacher(offering), new_assignment(course=course)
    with connection.cursor() as cur:
        cur.execute("SET LOCAL ROLE edu_app")

    commands.set_late_policy(teacher, offering.uuid, assignment.uuid, "manual", {}, None)
    commands.set_late_policy(teacher, offering.uuid, assignment.uuid, "cap", {"cap_percent": 50}, 1)

    for statement in (
        "UPDATE assignments_latepolicyversion SET mode = 'manual'",
        "DELETE FROM assignments_latepolicyversion",
    ):
        with pytest.raises(ProgrammingError, match="permission denied"), transaction.atomic():
            with connection.cursor() as cur:
                cur.execute(statement)
