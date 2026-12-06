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


def test_application_role_writes_attempts_and_answers_within_limits():
    from assignment_support import attempt_setup

    env = attempt_setup()
    with connection.cursor() as cur:
        cur.execute("SET LOCAL ROLE edu_app")

    attempt = commands.start_attempt(env.student, env.offering.uuid, env.assignment.uuid)
    commands.save_answer(env.student, attempt.uuid, "main", "a", None)
    commands.save_answer(env.student, attempt.uuid, "main", "b", 1)

    for statement in (
        "UPDATE assignments_attempt SET number = 9",
        "UPDATE assignments_attempt SET user_uuid = uuid_generate_v4()",
        "UPDATE assignments_attemptanswer SET slot = 'x'",
        "UPDATE assignments_attemptanswer SET attempt_id = 0",
        "DELETE FROM assignments_attempt",
        "DELETE FROM assignments_attemptanswer",
    ):
        with pytest.raises(ProgrammingError, match="permission denied"), transaction.atomic():
            with connection.cursor() as cur:
                cur.execute(statement)
