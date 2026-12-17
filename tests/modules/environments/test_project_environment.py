"""WORK-M1B-004, срез 2: постоянная среда проекта, критерии E1-E8"""

from datetime import timedelta
from uuid import uuid4

import pytest
from django.db import IntegrityError, transaction
from django.utils import timezone
from env_support import offering, student
from people import guest

from modules.audit.models import AuditEvent
from modules.environments import commands, queries
from modules.environments.contracts import ENGINE_VERSIONS, POSTGRESQL, SQLITE, TEMPLATE
from modules.environments.exceptions import Forbidden, NotFound, ValidationError
from modules.environments.models import Environment, Workspace
from modules.execution.routing import EngineRefused, resolve
from shared.actor import ActorContext, Role

pytestmark = pytest.mark.django_db


class Str(str):
    pass


BAD = [
    None, True, 1, "", " postgresql", "PostgreSQL", "postgresql ", "sqlite", "oracle", b"postgresql", ["postgresql"],
    "a\x00b", "\ud800", "x" * 200_000, Str("postgresql"), "postgr\u0435sql",
]  # fmt: skip


def open_env(who, off=None, project=None, engine=POSTGRESQL):
    return commands.open_project_environment(who, off or offering(), project or uuid4(), engine)


def test_the_owner_gets_a_pinned_postgresql_project_environment():
    user, who = student()
    off, project = offering(), uuid4()

    ref = open_env(who, off, project)

    assert (ref.kind, ref.engine, ref.engine_version) == ("project", POSTGRESQL, ENGINE_VERSIONS[POSTGRESQL])
    ws = Workspace.objects.get()
    assert (ws.kind, ws.scope_uuid, ws.offering_uuid, ws.owner_id) == ("project", project, off, user.uuid)


def test_repeating_the_open_returns_the_same_environment():
    _, who = student()
    off, project = offering(), uuid4()

    first = open_env(who, off, project)
    again = open_env(who, off, project)

    assert again.uuid == first.uuid and Environment.objects.count() == 1


@pytest.mark.parametrize("engine", BAD)
def test_a_substituted_engine_is_refused_and_audited(engine):
    _, who = student()

    with pytest.raises(ValidationError):
        open_env(who, engine=engine)

    assert Workspace.objects.count() == 0
    event = AuditEvent.objects.get(action="environment.engine_substitution_refused")
    assert len(str(event.data)) < 200


def test_only_the_owner_signed_in_opens_it():
    with pytest.raises(Forbidden):
        open_env(guest())
    assert Workspace.objects.count() == 0


def test_two_projects_of_one_student_have_two_environments():
    _, who = student()
    off = offering()

    one, two = open_env(who, off, uuid4()), open_env(who, off, uuid4())

    assert one.uuid != two.uuid and Workspace.objects.count() == 2


def test_find_project_returns_only_the_owners_environment():
    _, who = student()
    _, other = student()
    off, project = offering(), uuid4()
    ref = open_env(who, off, project)

    assert queries.find_project(who, project).uuid == ref.uuid
    assert queries.find_project(other, project) is None
    assert queries.find_project(who, uuid4()) is None


def test_a_project_environment_is_never_reset():
    _, who = student()
    ref = open_env(who)

    with pytest.raises(ValidationError):
        commands.reset(who, ref.uuid, ref.generation, TEMPLATE)
    assert Environment.objects.get().current_generation == ref.generation


def test_the_idle_archiver_does_not_touch_a_project_environment():
    _, who = student()
    ref = open_env(who)
    version = Environment.objects.get().version
    Environment.objects.update(status="ready", last_activity_at=timezone.now() - timedelta(days=60))
    service = ActorContext(user_uuid=None, correlation_id=uuid4(), roles=(Role("service"),))

    with pytest.raises(NotFound):
        commands.archive_idle(service, ref.uuid, version)
    assert Environment.objects.get().status == "ready"


def test_a_sandbox_choice_leaves_the_project_environment_alone():
    _, who = student()
    off, project = offering(), uuid4()
    project_env = open_env(who, off, project)

    commands.open_sandbox(who, off, SQLITE)
    commands.open_sandbox(who, off, POSTGRESQL)

    again = queries.find_project(who, project)
    assert (again.uuid, again.engine, again.engine_version) == (
        project_env.uuid,
        POSTGRESQL,
        ENGINE_VERSIONS[POSTGRESQL],
    )
    assert Workspace.objects.filter(kind="project").count() == 1


def test_the_gateway_routes_a_project_to_postgresql_only():
    resolve("project", POSTGRESQL, ENGINE_VERSIONS[POSTGRESQL])
    with pytest.raises(EngineRefused):
        resolve("project", SQLITE, ENGINE_VERSIONS[SQLITE])


def test_the_database_knows_the_project_kind_and_nothing_else():
    user, _ = student()

    Workspace.objects.create(owner_id=user.uuid, offering_uuid=uuid4(), kind="project", scope_uuid=uuid4())
    with pytest.raises(IntegrityError), transaction.atomic():
        Workspace.objects.create(owner_id=user.uuid, offering_uuid=uuid4(), kind="exam", scope_uuid=uuid4())


def test_a_failed_project_environment_can_be_reset_but_a_ready_one_cannot():
    _, who = student()
    ref = open_env(who)

    Environment.objects.update(status="failed")
    again = commands.reset(who, ref.uuid, ref.generation, TEMPLATE)

    assert again.generation == ref.generation + 1
    Environment.objects.update(status="ready")
    with pytest.raises(ValidationError):
        commands.reset(who, ref.uuid, again.generation, TEMPLATE)


def test_the_idle_list_never_contains_a_project_environment():
    _, who = student()
    open_env(who)
    Environment.objects.update(status="ready", last_activity_at=timezone.now() - timedelta(days=60))
    service = ActorContext(user_uuid=None, correlation_id=uuid4(), roles=(Role("service"),))

    assert queries.idle(service) == ()
