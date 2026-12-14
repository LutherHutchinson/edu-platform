"""Очистка неактивных баз и восстановление (WORK-M1A-030, срез 1)."""

from datetime import timedelta
from uuid import uuid4

import pytest
from env_support import make_template, offering, student
from people import actor

from modules.audit.models import AuditEvent
from modules.environments import commands, queries
from modules.environments.exceptions import Conflict, Forbidden, NotFound, VersionConflict
from modules.environments.models import Environment, EnvironmentGeneration, Snapshot
from modules.operations.models import Operation
from shared.actor import ActorContext, Role

pytestmark = pytest.mark.django_db


def service():
    return ActorContext(user_uuid=None, correlation_id=uuid4(), roles=(Role("service"),))


def ready_env(idle_days=15, **state):
    user, who = student()
    ref = commands.ensure(who, user.uuid, offering(), "practice", uuid4(), make_template().uuid)
    age(ref, idle_days, **({"status": "ready"} | state))
    return who, ref


def age(ref, days, **state):
    Environment.objects.filter(uuid=ref.uuid).update(
        last_activity_at=row(ref).created_at - timedelta(days=days), **state
    )


def row(ref):
    return Environment.objects.get(uuid=ref.uuid)


def archive(ref):
    return commands.archive_idle(service(), ref.uuid, row(ref).version)


# AC-006-13
def test_an_idle_database_is_dropped():
    who, ref = ready_env()

    done = archive(ref)

    gen = EnvironmentGeneration.objects.get()
    assert (done.status, done.generation) == ("archived", 1)
    assert Operation.objects.filter(kind="environments.drop", idempotency_key=f"drop:{gen.uuid}").exists()
    event = AuditEvent.objects.get(action="environment.archived")
    assert event.object_uuid == ref.uuid and "env_" not in str(event.data)


@pytest.mark.parametrize(
    "state", [{"idle_days": 13}, {"status": "provisioning"}, {"status": "failed"}, {"frozen_by": uuid4()}]
)
def test_a_busy_or_recently_used_database_is_kept(state):
    _, ref = ready_env(**state)

    with pytest.raises(Conflict):
        archive(ref)

    assert row(ref).status != "archived"
    assert not Operation.objects.filter(kind="environments.drop").exists()


def test_a_stale_version_archives_nothing():
    _, ref = ready_env()

    with pytest.raises(VersionConflict):
        commands.archive_idle(service(), ref.uuid, row(ref).version - 1)


def test_only_the_scheduler_archives():
    who, ref = ready_env()

    with pytest.raises(Forbidden):
        commands.archive_idle(who, ref.uuid, row(ref).version)
    with pytest.raises(Forbidden):
        queries.idle(who)


def test_the_idle_list_holds_only_what_can_be_archived():
    _, stale = ready_env()
    ready_env(idle_days=1)
    ready_env(status="provisioning")
    ready_env(frozen_by=uuid4())
    check = ready_env()[1]
    Environment.objects.filter(uuid=check.uuid).update(profile="check")
    check_workspace = row(check).workspace
    check_workspace.kind = "check"
    check_workspace.save()

    assert [item[0] for item in queries.idle(service())] == [stale.uuid]


def test_the_idle_period_is_configurable(settings):
    _, ref = ready_env(idle_days=15)
    settings.ENVIRONMENT_IDLE_DAYS = 30

    assert queries.idle(service()) == ()


# AC-006-13
def test_opening_an_archived_database_builds_it_again_from_the_template():
    who, ref = ready_env()
    archive(ref)

    back = commands.resume(who, ref.uuid)
    again = commands.resume(who, ref.uuid)

    assert (back.generation, back.status) == (again.generation, again.status) == (2, "resetting")
    old, new = EnvironmentGeneration.objects.order_by("number")
    assert new.origin == "archive" and new.db_name != old.db_name
    assert Operation.objects.filter(kind="environments.provision", idempotency_key=f"provision:{new.uuid}").exists()
    assert queries.recreated(who, ref.uuid)


def test_ensure_brings_an_archived_database_back():
    user, who = student()
    course, scope, tpl = offering(), uuid4(), make_template().uuid
    ref = commands.ensure(who, user.uuid, course, "practice", scope, tpl)
    age(ref, 15, status="ready")
    archive(ref)

    back = commands.ensure(who, user.uuid, course, "practice", scope, tpl)

    assert (back.uuid, back.generation, back.status) == (ref.uuid, 2, "resetting")


@pytest.mark.parametrize("use", ["resume", "target"])
def test_using_a_database_postpones_the_cleanup(use):
    who, ref = ready_env()

    if use == "resume":
        commands.resume(who, ref.uuid)
    else:
        queries.target(who, ref.uuid, 1)

    with pytest.raises(Conflict):
        archive(ref)
    assert not queries.recreated(who, ref.uuid)


def test_a_foreign_database_is_not_resumed():
    _, ref = ready_env()

    with pytest.raises(NotFound):
        commands.resume(actor(user=uuid4()), ref.uuid)


def snapshot_of(ref, status="ready", generation=1):
    return Snapshot.objects.create(
        environment=row(ref),
        generation=generation,
        db_name=f"snap_{uuid4().hex[:16]}",
        status=status,
        size=1000,
        token=uuid4(),
    )


# AC-006-14
def test_an_archived_database_remembers_the_snapshot_it_comes_back_from():
    who, ref = ready_env()
    snap = snapshot_of(ref)

    commands.archive_idle(service(), ref.uuid, row(ref).version, snap.uuid)
    commands.resume(who, ref.uuid)

    new = EnvironmentGeneration.objects.get(number=2)
    assert (new.origin, new.restored_from) == ("snapshot", snap)
    assert not queries.recreated(who, ref.uuid)


@pytest.mark.parametrize("case", ["foreign", "preparing", "unknown"])
def test_only_a_ready_snapshot_of_the_same_database_is_accepted(case):
    _, ref = ready_env()
    other = ready_env()[1]
    uuid = {
        "foreign": lambda: snapshot_of(other).uuid,
        "preparing": lambda: snapshot_of(ref, status="preparing").uuid,
        "unknown": uuid4,
    }[case]()

    with pytest.raises(NotFound):
        commands.archive_idle(service(), ref.uuid, row(ref).version, uuid)

    assert row(ref).status == "ready"


def test_the_saved_state_belongs_to_the_generation_it_was_taken_from():
    who, ref = ready_env()
    snap = snapshot_of(ref)
    first = EnvironmentGeneration.objects.get()

    state = queries.saved_state(service(), ref.uuid, snap.uuid)

    assert (state.generation, state.since, state.size) == (first.uuid, snap.created_at, 1000)
    Environment.objects.filter(uuid=ref.uuid).update(current_generation=2)
    EnvironmentGeneration.objects.create(environment=row(ref), number=2, db_name="env_other", db_role="env_other")
    assert queries.saved_state(service(), ref.uuid, snap.uuid) is None
    EnvironmentGeneration.objects.filter(number=2).update(origin="snapshot", restored_from=snap)
    assert queries.saved_state(service(), ref.uuid, snap.uuid).since is None
    with pytest.raises(Forbidden):
        queries.saved_state(who, ref.uuid, snap.uuid)
