from uuid import uuid4

import pytest
from env_support import make_template, offering, student
from people import guest

from modules.audit.models import AuditEvent
from modules.environments import commands, queries
from modules.environments.exceptions import Conflict, NotFound, ValidationError, VersionConflict
from modules.environments.models import Environment, EnvironmentGeneration
from modules.operations.models import Operation

pytestmark = pytest.mark.django_db


def ready_env(status="ready"):
    user, who = student()
    ref = commands.ensure(who, user.uuid, offering(), "practice", uuid4(), make_template().uuid)
    Environment.objects.update(status=status)
    return who, ref


def test_reset_moves_to_the_next_generation_and_queues_both_operations():
    who, ref = ready_env()
    old = EnvironmentGeneration.objects.get().db_name

    new = commands.reset(who, ref.uuid, 1, "template")

    assert (new.uuid, new.generation, new.status) == (ref.uuid, 2, "resetting")
    gens = {g.number: g for g in EnvironmentGeneration.objects.all()}
    assert gens[2].origin == "template" and gens[2].db_name != old
    assert Operation.objects.filter(kind="environments.provision", idempotency_key=f"provision:{gens[2].uuid}")
    assert Operation.objects.filter(kind="environments.drop", idempotency_key=f"drop:{gens[1].uuid}")
    assert queries.get(who, ref.uuid).generation == 2


def test_reset_is_audited_without_database_names():
    who, ref = ready_env()

    commands.reset(who, ref.uuid, 1, "template")

    event = AuditEvent.objects.get(action="environment.reset")
    assert (event.object_type, event.object_uuid) == ("environment", ref.uuid)
    assert "env_" not in str(event.data)


# F-ENV-06
def test_stale_expected_generation_is_a_version_conflict_and_changes_nothing():
    who, ref = ready_env()
    commands.reset(who, ref.uuid, 1, "template")
    Environment.objects.update(status="ready")

    with pytest.raises(VersionConflict):
        commands.reset(who, ref.uuid, 1, "template")

    assert (queries.get(who, ref.uuid).generation, EnvironmentGeneration.objects.count()) == (2, 2)


@pytest.mark.parametrize("status", ["provisioning", "resetting", "archiving", "archived"])
def test_busy_environment_cannot_be_reset(status):
    who, ref = ready_env(status)

    with pytest.raises(Conflict) as err:
        commands.reset(who, ref.uuid, 1, "template")

    assert not isinstance(err.value, VersionConflict)
    assert EnvironmentGeneration.objects.count() == 1


def test_failed_environment_can_be_reset():
    who, ref = ready_env("failed")

    assert commands.reset(who, ref.uuid, 1, "template").generation == 2


def test_other_sources_are_refused_in_this_task():
    who, ref = ready_env()

    with pytest.raises(ValidationError):
        commands.reset(who, ref.uuid, 1, "snapshot")


# F-ENV-08
def test_foreign_unknown_and_guest_resets_look_the_same():
    who, ref = ready_env()
    _, stranger = student()
    errors = []

    for caller, target in ((stranger, ref.uuid), (stranger, uuid4()), (guest(), ref.uuid)):
        with pytest.raises(NotFound) as err:
            commands.reset(caller, target, 1, "template")
        errors.append(str(err.value))

    assert len(set(errors)) == 1
    assert queries.get(who, ref.uuid).generation == 1


def test_audit_failure_rolls_the_reset_back(monkeypatch):
    who, ref = ready_env()

    def broken(*args, **kwargs):
        raise RuntimeError("audit is down")

    monkeypatch.setattr("modules.environments.commands.audit.record", broken)

    with pytest.raises(RuntimeError):
        commands.reset(who, ref.uuid, 1, "template")

    env = queries.get(who, ref.uuid)
    assert (env.generation, env.status) == (1, "ready")
    assert EnvironmentGeneration.objects.count() == 1
