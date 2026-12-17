from uuid import uuid4

import pytest
from django.db import ProgrammingError, connection, transaction
from env_support import make_template, offering, student
from people import actor, guest

from modules.audit.models import AuditEvent
from modules.environments import commands, queries
from modules.environments.exceptions import Forbidden, NotFound, ValidationError
from modules.environments.models import Environment, EnvironmentGeneration, EnvironmentTemplate, Workspace
from modules.operations.models import Operation

pytestmark = pytest.mark.django_db


def ensure(who, user, kind="practice", scope=None, tpl=None, off=None):
    if kind == "sandbox":
        return commands.open_sandbox(who, off or offering(), "postgresql")
    scope = scope if scope is not None else uuid4()
    return commands.ensure(who, user.uuid, off or offering(), kind, scope, (tpl or make_template()).uuid)


# F-ENV-01 (запись состояния; сама база строится воркером в срезе 3)
def test_ensure_creates_environment_generation_and_provisioning_operation():
    user, who = student()
    tpl = make_template(version="18.2")

    ref = ensure(who, user, tpl=tpl)

    assert (ref.kind, ref.status, ref.generation) == ("practice", "provisioning", 1)
    assert (ref.engine, ref.engine_version) == ("postgresql", "18.2")
    gen = EnvironmentGeneration.objects.get()
    assert (gen.number, gen.origin, gen.db_name, gen.db_role) == (1, "template", gen.db_role, gen.db_name)
    assert gen.uuid
    assert gen.db_name.startswith("env_") and len(gen.db_name) == 20
    op = Operation.objects.get()
    assert (op.kind, op.status, op.actor_uuid) == ("environments.provision", "queued", user.uuid)
    assert op.idempotency_key == f"provision:{gen.uuid}" and gen.db_name not in op.idempotency_key


# F-ENV-02
def test_sandbox_is_a_separate_environment_with_its_own_profile():
    user, who = student()
    off = offering()

    practice = ensure(who, user, "practice", off=off)
    sandbox = ensure(who, user, "sandbox", off=off)

    assert practice.uuid != sandbox.uuid
    assert (practice.profile, sandbox.profile) == ("practice", "sandbox")
    assert EnvironmentGeneration.objects.values("db_name").distinct().count() == 2


# F-ENV-03
def test_same_key_returns_the_same_environment():
    user, who = student()
    off, scope, tpl = offering(), uuid4(), make_template()

    first = commands.ensure(who, user.uuid, off, "practice", scope, tpl.uuid)
    second = commands.ensure(who, user.uuid, off, "practice", scope, tpl.uuid)

    assert first.uuid == second.uuid
    assert (Workspace.objects.count(), Environment.objects.count(), Operation.objects.count()) == (1, 1, 1)


def test_other_scope_or_owner_gets_another_environment():
    user, who = student()
    other, other_who = student()
    off, scope, tpl = offering(), uuid4(), make_template()

    base = commands.ensure(who, user.uuid, off, "practice", scope, tpl.uuid)

    assert commands.ensure(who, user.uuid, off, "practice", uuid4(), tpl.uuid).uuid != base.uuid
    assert commands.ensure(other_who, other.uuid, off, "practice", scope, tpl.uuid).uuid != base.uuid


@pytest.mark.parametrize(
    "kind, scope",
    [("practice", None), ("check", None), ("sandbox", uuid4()), ("other", uuid4())],
)
def test_scope_rules_by_kind(kind, scope):
    user, who = student()

    with pytest.raises(ValidationError):
        commands.ensure(who, user.uuid, offering(), kind, scope, make_template().uuid)

    assert not Workspace.objects.exists()


def test_unknown_template_is_not_found():
    user, who = student()

    with pytest.raises(NotFound):
        commands.ensure(who, user.uuid, offering(), "practice", uuid4(), uuid4())

    assert not Workspace.objects.exists()


# F-ENV-11
@pytest.mark.parametrize("make_actor", [lambda user: guest(), lambda user: actor(user=uuid4())])
def test_only_the_owner_may_ensure(make_actor):
    user, _ = student()

    with pytest.raises(Forbidden):
        commands.ensure(make_actor(user), user.uuid, offering(), "practice", uuid4(), make_template().uuid)

    assert not Workspace.objects.exists()


def test_get_returns_state_without_database_names():
    user, who = student()
    ref = ensure(who, user)

    got = queries.get(who, ref.uuid)

    assert got == ref
    assert not {"db_name", "db_role", "password"} & set(vars(got))


# F-ENV-08
def test_foreign_and_unknown_environments_look_the_same():
    user, who = student()
    _, stranger = student()
    ref = ensure(who, user)

    with pytest.raises(NotFound) as foreign:
        queries.get(stranger, ref.uuid)
    with pytest.raises(NotFound) as unknown:
        queries.get(stranger, uuid4())

    assert str(foreign.value) == str(unknown.value)


def test_guest_cannot_read_an_environment():
    user, who = student()
    ref = ensure(who, user)

    with pytest.raises(NotFound):
        queries.get(guest(), ref.uuid)


def test_creation_is_audited_once_without_database_names():
    user, who = student()
    tpl = make_template()
    off, scope = offering(), uuid4()

    ref = commands.ensure(who, user.uuid, off, "practice", scope, tpl.uuid)
    commands.ensure(who, user.uuid, off, "practice", scope, tpl.uuid)

    event = AuditEvent.objects.get(action="environment.created")
    assert (event.object_type, event.object_uuid, event.actor_uuid) == ("environment", ref.uuid, user.uuid)
    assert "env_" not in str(event.data) and tpl.init_script not in str(event.data)


# F-ENV-12
def test_audit_failure_leaves_no_environment_and_no_operation(monkeypatch):
    user, who = student()

    def broken(*args, **kwargs):
        raise RuntimeError("audit is down")

    monkeypatch.setattr("modules.environments.commands.audit.record", broken)

    with pytest.raises(RuntimeError), transaction.atomic():
        ensure(who, user)

    counts = (Workspace.objects.count(), Environment.objects.count(), Operation.objects.count())
    assert counts == (0, 0, 0)


def test_ensure_leaves_no_names_or_scripts_in_logs(caplog):
    user, who = student()

    with caplog.at_level("DEBUG"):
        ensure(who, user)

    assert "env_" not in caplog.text and "CREATE TABLE" not in caplog.text


def test_app_role_cannot_delete_or_rewrite_history():
    user, who = student()
    ref = ensure(who, user)
    with connection.cursor() as cur:
        cur.execute("SET LOCAL ROLE edu_app")

    queries.get(who, ref.uuid)

    for sql in (
        "DELETE FROM environments_environment",
        "DELETE FROM environments_workspace",
        "DELETE FROM environments_environmentgeneration",
        "DELETE FROM environments_environmenttemplate",
        "UPDATE environments_environmenttemplate SET init_script = 'x'",
        "UPDATE environments_environmentgeneration SET db_name = 'x'",
        "UPDATE environments_workspace SET kind = 'sandbox'",
        "UPDATE environments_environment SET engine = 'x'",
        "UPDATE environments_environment SET template_id = 1",
    ):
        with pytest.raises(ProgrammingError, match="permission denied"), transaction.atomic():
            with connection.cursor() as cur:
                cur.execute(sql)


def test_app_role_may_change_only_the_state_columns_of_an_environment():
    user, who = student()
    ensure(who, user)
    with connection.cursor() as cur:
        cur.execute("SET LOCAL ROLE edu_app")
        cur.execute("UPDATE environments_environment SET status = 'ready', current_generation = 2, version = 2")


def test_templates_are_immutable_by_grants_but_app_can_read_them():
    tpl = make_template()
    with connection.cursor() as cur:
        cur.execute("SET LOCAL ROLE edu_app")
        cur.execute("SELECT count(*) FROM environments_environmenttemplate")
        assert cur.fetchone()[0] == 1
    assert EnvironmentTemplate.objects.get(uuid=tpl.uuid)
