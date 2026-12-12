"""Закрытие проверочных копий: удаление базы и скрытие среды kind check от студента (WORK-M1A-003, срез 4б)."""

from dataclasses import replace
from uuid import uuid4

import pytest
from cluster_support import clean_cluster, db_of, make_ready, prov, run_provision  # noqa: F401
from people import actor

from modules.audit.models import AuditEvent
from modules.environments import commands, queries
from modules.environments.exceptions import Conflict, NotFound
from modules.environments.models import Environment
from modules.environments.provisioner import check_provisioner
from modules.operations import worker
from modules.operations.models import Operation
from shared.actor import Role

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("clean_cluster")]


def serviced(who):
    return replace(who, roles=(Role("service"),))


def copy_for(who, ref):
    token = uuid4()
    commands.freeze(who, ref.uuid, ref.generation, token)
    try:
        snap = commands.snapshot(who, ref.uuid, token)
    finally:
        commands.unfreeze(who, ref.uuid, token)
    box = commands.create_check_copy(who, snap.uuid, uuid4())
    run_provision(box, 1)
    return box


def drop_op(box):
    gen = Environment.objects.get(uuid=box.uuid).generations.get(number=1)
    return Operation.objects.get(kind="environments.drop", idempotency_key=f"drop:{gen.uuid}")


# AC-010-05
def test_the_owner_without_the_service_role_does_not_see_the_check_copy():
    _, who, ref = make_ready()
    box = copy_for(who, ref)

    with pytest.raises(NotFound):
        queries.get(who, box.uuid)
    with pytest.raises(NotFound):
        queries.target(who, box.uuid, 1)

    assert queries.get(serviced(who), box.uuid).kind == "check"
    assert queries.target(serviced(who), box.uuid, 1).generation == 1


def test_the_own_working_environment_stays_visible():
    _, who, ref = make_ready()

    assert queries.get(who, ref.uuid).kind == "practice"
    assert queries.get(serviced(who), ref.uuid).kind == "practice"


def test_dropping_a_check_copy_closes_it_and_removes_the_database():
    _, who, ref = make_ready()
    box = copy_for(who, ref)
    name = db_of(box)

    done = commands.drop_check_copy(serviced(who), box.uuid)

    assert done.status == "archived"
    with pytest.raises(Conflict):
        queries.target(serviced(who), box.uuid, 1)
    assert check_provisioner.exists(name)
    worker.execute(drop_op(box).uuid)
    assert not check_provisioner.exists(name)
    assert AuditEvent.objects.filter(action="environment.check_copy_dropped").count() == 1


def test_dropping_twice_is_safe():
    _, who, ref = make_ready()
    box = copy_for(who, ref)

    commands.drop_check_copy(serviced(who), box.uuid)
    again = commands.drop_check_copy(serviced(who), box.uuid)

    assert again.status == "archived"
    assert Operation.objects.filter(kind="environments.drop").count() == 1
    assert AuditEvent.objects.filter(action="environment.check_copy_dropped").count() == 1


def test_a_copy_that_is_still_provisioning_can_be_dropped_and_is_not_reopened():
    _, who, ref = make_ready()
    token = uuid4()
    commands.freeze(who, ref.uuid, ref.generation, token)
    snap = commands.snapshot(who, ref.uuid, token)
    commands.unfreeze(who, ref.uuid, token)
    box = commands.create_check_copy(who, snap.uuid, uuid4())

    commands.drop_check_copy(serviced(who), box.uuid)
    run_provision(box, 1)

    assert Environment.objects.get(uuid=box.uuid).status == "archived"
    assert not check_provisioner.exists(db_of(box))
    assert not prov.exists(db_of(box))


@pytest.mark.parametrize("target", ["practice", "other"])
def test_only_the_service_drops_and_only_check_copies(target):
    user, who, ref = make_ready()
    box = copy_for(who, ref)

    with pytest.raises(NotFound):
        commands.drop_check_copy(who, box.uuid)
    with pytest.raises(NotFound):
        commands.drop_check_copy(serviced(who), ref.uuid if target == "practice" else uuid4())
    with pytest.raises(NotFound):
        commands.drop_check_copy(serviced(actor(user=uuid4())), box.uuid)

    assert Environment.objects.get(uuid=ref.uuid).status == "ready"
    assert Environment.objects.get(uuid=box.uuid).status == "ready"
    assert prov.exists(db_of(ref))
