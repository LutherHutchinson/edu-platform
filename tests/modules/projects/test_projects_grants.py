import pytest
from django.db import ProgrammingError, connection, transaction
from project_support import setup, topic

from modules.projects import commands

pytestmark = pytest.mark.django_db


def test_the_application_role_writes_but_never_rewrites_history_topics_or_stages():
    offering, teacher, student = setup()
    with connection.cursor() as cur:
        cur.execute("SET LOCAL ROLE edu_app")

    project = commands.open_project(student, offering.uuid)
    t = topic(teacher, offering)
    commands.choose_topic(student, project.uuid, t.uuid)
    commands.confirm_topic(teacher, project.uuid)
    commands.assign_context(teacher, project.uuid, "apk", "причина")
    commands.add_stage(teacher, offering.uuid, 1, "Этап", None)

    for statement in (
        "UPDATE projects_projectcontextchange SET reason = 'x'",
        "DELETE FROM projects_projectcontextchange",
        "UPDATE projects_projecttopic SET title = 'x'",
        "DELETE FROM projects_projecttopic",
        "UPDATE projects_projectstage SET title = 'x'",
        "DELETE FROM projects_projectstage",
        "UPDATE projects_project SET user_uuid = gen_random_uuid()",
        "UPDATE projects_project SET enrollment_uuid = gen_random_uuid()",
        "DELETE FROM projects_project",
    ):
        with pytest.raises(ProgrammingError), transaction.atomic():
            with connection.cursor() as cur:
                cur.execute(statement)
