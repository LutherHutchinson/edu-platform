"""WORK-M1B-002, срез 5: выбор СУБД в песочнице, критерии B1-B8"""

from uuid import uuid4

import pytest
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from env_support import make_template, offering, student
from test_sqlite_environments import SCRIPT, provision, runner  # noqa: F401

from modules.environments import commands, queries
from modules.environments.contracts import ENGINE_VERSIONS, POSTGRESQL, SQLITE
from modules.environments.exceptions import Forbidden, ValidationError
from modules.environments.models import Environment, EnvironmentGeneration, EnvironmentTemplate, Workspace

pytestmark = pytest.mark.django_db

BAD_ENGINES = [None, True, 1, "", " sqlite", "SQLite", "sqlite ", "oracle", b"sqlite", ["sqlite"], {"a": 1}]


def test_postgres_and_sqlite_sandboxes_of_one_student_are_separate():
    user, who = student()
    off = offering()

    pg = commands.open_sandbox(who, off, POSTGRESQL)
    lite = commands.open_sandbox(who, off, SQLITE)

    assert pg.uuid != lite.uuid and (pg.engine, lite.engine) == (POSTGRESQL, SQLITE)
    assert (pg.kind, lite.kind) == ("sandbox", "sandbox")
    assert Workspace.objects.filter(kind="sandbox").count() == 2
    names = set(EnvironmentGeneration.objects.values_list("db_name", flat=True))
    assert len(names) == 2


def test_a_repeated_open_returns_the_same_environment_and_keeps_its_engine():
    user, who = student()
    off = offering()
    first = commands.open_sandbox(who, off, SQLITE)

    again = commands.open_sandbox(who, off, SQLITE)
    other = commands.open_sandbox(who, off, POSTGRESQL)

    assert again.uuid == first.uuid and again.engine == SQLITE
    assert other.uuid != first.uuid
    assert Environment.objects.get(uuid=first.uuid).engine == SQLITE


@pytest.mark.parametrize("engine", BAD_ENGINES)
def test_a_bad_engine_is_refused_and_creates_nothing(engine):
    user, who = student()

    with pytest.raises(ValidationError):
        commands.open_sandbox(who, offering(), engine)

    assert (Workspace.objects.count(), Environment.objects.count(), EnvironmentTemplate.objects.count()) == (0, 0, 0)


def test_the_server_picks_the_template_and_the_pinned_version():
    user, who = student()
    off = offering()

    ref = commands.open_sandbox(who, off, SQLITE)
    commands.open_sandbox(student()[1], offering(), SQLITE)

    env = Environment.objects.get(uuid=ref.uuid)
    assert (env.engine, env.engine_version) == (SQLITE, ENGINE_VERSIONS[SQLITE])
    assert (env.template.engine, env.template.engine_version) == (SQLITE, ENGINE_VERSIONS[SQLITE])
    assert EnvironmentTemplate.objects.filter(engine=SQLITE).count() == 1


def test_the_open_command_takes_no_template_or_version():
    import inspect

    names = set(inspect.signature(commands.open_sandbox).parameters)

    assert names == {"actor", "offering", "engine"}


def test_a_sandbox_choice_does_not_touch_the_practice_environment():
    user, who = student()
    off, scope = offering(), uuid4()
    practice = commands.ensure(who, user.uuid, off, "practice", scope, make_template().uuid)

    commands.open_sandbox(who, off, SQLITE)

    row = Environment.objects.get(uuid=practice.uuid)
    assert (row.engine, row.workspace.engine, row.current_generation) == (POSTGRESQL, None, 1)
    assert queries.get(who, practice.uuid).engine == POSTGRESQL


def test_only_the_owner_opens_a_sandbox():
    _, who = student()
    _, stranger = student()

    ref = commands.open_sandbox(who, offering(), POSTGRESQL)

    assert ref.uuid
    with pytest.raises(Forbidden):
        commands.open_sandbox(type(who)(user_uuid=None, correlation_id=uuid4()), offering(), POSTGRESQL)


def test_the_database_keeps_the_engine_consistent_with_the_kind():
    user, _ = student()
    base = {"owner_id": user.uuid, "offering_uuid": uuid4()}

    with pytest.raises(IntegrityError), transaction.atomic():
        Workspace.objects.create(kind="sandbox", scope_uuid=None, engine=None, **base)
    with pytest.raises(IntegrityError), transaction.atomic():
        Workspace.objects.create(kind="practice", scope_uuid=uuid4(), engine=POSTGRESQL, **base)
    Workspace.objects.create(kind="sandbox", scope_uuid=None, engine=POSTGRESQL, **base)
    with pytest.raises(IntegrityError), transaction.atomic():
        Workspace.objects.create(kind="sandbox", scope_uuid=None, engine=POSTGRESQL, **base)
    Workspace.objects.create(kind="sandbox", scope_uuid=None, engine=SQLITE, **base)


@pytest.mark.django_db(transaction=True)
def test_the_migration_backfills_existing_sandboxes_and_is_reversible():
    executor = MigrationExecutor(connection)
    before = [("environments", "0016_environment_archived_from")]
    executor.migrate(before)
    old = executor.loader.project_state(before).apps
    user, _ = student()
    owner = old.get_model("environments", "Workspace")
    owner.objects.create(owner_id=user.uuid, offering_uuid=uuid4(), kind="sandbox", scope_uuid=None)
    owner.objects.create(owner_id=user.uuid, offering_uuid=uuid4(), kind="practice", scope_uuid=uuid4())

    executor = MigrationExecutor(connection)
    executor.migrate(executor.loader.graph.leaf_nodes())

    engines = dict(Workspace.objects.values_list("kind", "engine"))
    assert engines == {"sandbox": POSTGRESQL, "practice": None}
    executor = MigrationExecutor(connection)
    executor.migrate(before)
    executor = MigrationExecutor(connection)
    executor.migrate(executor.loader.graph.leaf_nodes())
    assert Workspace.objects.count() == 2


def test_a_sqlite_sandbox_is_built_in_the_sqlite_runner(runner):  # noqa: F811
    user, who = student()
    ref = commands.open_sandbox(who, offering(), SQLITE)

    gen = provision(ref)

    assert queries.get(who, ref.uuid).status == "ready"
    assert runner.ready(gen.db_name, 1)
    assert SCRIPT  # шаблон песочницы системный и пустой, скрипт автора здесь не участвует
