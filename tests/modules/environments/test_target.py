"""Запрос target: единственное место, где имя базы покидает environments (WORK-M1A-013, срез 1)."""

import dataclasses
from uuid import uuid4

import pytest
from env_support import make_template, offering, student
from people import actor, guest

from modules.environments import commands, queries
from modules.environments.contracts import READY, SANDBOX
from modules.environments.exceptions import Conflict, NotFound, VersionConflict
from modules.environments.models import Environment, EnvironmentGeneration

pytestmark = pytest.mark.django_db


def ready_env():
    user, a = student()
    ref = commands.ensure(a, user.uuid, offering(), SANDBOX, None, make_template().uuid)
    Environment.objects.filter(uuid=ref.uuid).update(status=READY)
    return user, a, ref


def test_owner_gets_the_target_of_the_current_generation():
    _, a, ref = ready_env()

    target = queries.target(a, ref.uuid, 1)

    assert target.db_name == EnvironmentGeneration.objects.get().db_name
    assert (target.generation, target.engine, target.engine_version) == (1, "postgresql", "18")


def test_target_is_immutable_and_does_not_show_the_database_name_in_logs():
    _, a, ref = ready_env()

    target = queries.target(a, ref.uuid, 1)

    assert dataclasses.is_dataclass(target) and target.__dataclass_params__.frozen
    assert target.db_name not in repr(target)


def test_foreign_unknown_and_guest_get_the_same_refusal():
    _, _, ref = ready_env()
    other = student()[1]

    errors = set()
    for who, env in [(other, ref.uuid), (actor(user=student()[0].uuid), uuid4()), (guest(), ref.uuid)]:
        with pytest.raises(NotFound) as err:
            queries.target(who, env, 1)
        errors.add(str(err.value))

    assert len(errors) == 1


def test_not_ready_environment_is_a_conflict():
    user, a = student()
    ref = commands.ensure(a, user.uuid, offering(), SANDBOX, None, make_template().uuid)

    with pytest.raises(Conflict):
        queries.target(a, ref.uuid, 1)


def test_other_generation_number_is_a_version_conflict():
    _, a, ref = ready_env()

    with pytest.raises(VersionConflict):
        queries.target(a, ref.uuid, 2)


def test_generation_target_of_the_owner_works_for_any_generation():
    _, a, ref = ready_env()
    cur = queries.target(a, ref.uuid, 1)
    gen = EnvironmentGeneration.objects.get()

    found = queries.generation_target(a, gen.uuid)

    assert found == cur
    assert found.generation_uuid == gen.uuid


def test_generation_target_does_not_open_foreign_or_unknown_generation():
    _, _, ref = ready_env()
    gen = EnvironmentGeneration.objects.get()

    for who, uuid in [(student()[1], gen.uuid), (guest(), gen.uuid), (student()[1], uuid4())]:
        with pytest.raises(NotFound):
            queries.generation_target(who, uuid)
