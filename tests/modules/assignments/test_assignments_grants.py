import pytest
from assignment_support import content, new_assignment, publish
from django.db import ProgrammingError, connection, transaction
from env_support import make_template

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
