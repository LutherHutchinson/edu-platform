"""Среда проекта из модуля projects (WORK-M1B-004, срез 2)."""

import pytest
from course_support import enroll, make_offering, make_teacher
from people import guest
from project_support import setup, stranger

from modules.audit.models import AuditEvent
from modules.courses.models import Enrollment
from modules.environments import queries as environments
from modules.environments.models import Workspace
from modules.projects import commands
from modules.projects.exceptions import Forbidden, NotFound, ValidationError

pytestmark = pytest.mark.django_db


def opened():
    offering, teacher, student = setup()
    return offering, teacher, student, commands.open_project(student, offering.uuid)


def test_the_owner_opens_the_environment_of_their_project():
    offering, _, student, project = opened()

    ref = commands.open_environment(student, project.uuid, "postgresql")

    assert (ref.kind, ref.engine) == ("project", "postgresql")
    assert environments.find_project(student, project.uuid).uuid == ref.uuid


def test_two_tabs_get_the_same_environment():
    _, _, student, project = opened()

    first = commands.open_environment(student, project.uuid, "postgresql")
    again = commands.open_environment(student, project.uuid, "postgresql")

    assert first.uuid == again.uuid and Workspace.objects.filter(kind="project").count() == 1


def test_only_the_owner_with_an_active_enrollment_opens_it():
    offering, teacher, student, project = opened()
    other = enroll(offering, teacher)

    for who in (other, teacher, stranger(), make_teacher(make_offering(1))):
        with pytest.raises((NotFound, Forbidden)):
            commands.open_environment(who, project.uuid, "postgresql")
    with pytest.raises(Forbidden):
        commands.open_environment(guest(), project.uuid, "postgresql")
    Enrollment.objects.filter(user_id=student.user_uuid).update(status="withdrawn")
    with pytest.raises(NotFound):
        commands.open_environment(student, project.uuid, "postgresql")
    assert Workspace.objects.filter(kind="project").count() == 0


@pytest.mark.parametrize("engine", ["sqlite", "SQLite", "postgresql ", "", None, 18])
def test_a_substituted_engine_is_refused_and_audited(engine):
    _, _, student, project = opened()

    with pytest.raises(ValidationError):
        commands.open_environment(student, project.uuid, engine)

    assert Workspace.objects.filter(kind="project").count() == 0
    assert AuditEvent.objects.filter(action="environment.engine_substitution_refused").count() == 1


def test_an_unknown_project_is_not_available():
    from uuid import uuid4

    _, _, student, _ = opened()

    with pytest.raises(NotFound):
        commands.open_environment(student, uuid4(), "postgresql")


def test_only_the_owner_with_an_active_enrollment_holds_the_project():
    offering, teacher, student, project = opened()

    commands.hold_project(student, project.uuid)

    for who in (enroll(offering, teacher), teacher, stranger()):
        with pytest.raises(NotFound):
            commands.hold_project(who, project.uuid)
    with pytest.raises(Forbidden):
        commands.hold_project(guest(), project.uuid)
    Enrollment.objects.filter(user_id=student.user_uuid).update(status="withdrawn")
    with pytest.raises(NotFound):
        commands.hold_project(student, project.uuid)
