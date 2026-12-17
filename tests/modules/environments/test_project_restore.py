"""WORK-M1B-004, срез 3: восстановление среды проекта, критерии K2-K6"""

from types import SimpleNamespace
from uuid import uuid4

import pytest
from cluster_support import clean_cluster, connect_as, db_names, db_of, prov, run_provision  # noqa: F401
from django.db import transaction
from env_support import make_template, offering, student

from modules.environments import commands, provisioning, queries
from modules.environments.contracts import TEMPLATE
from modules.environments.exceptions import Conflict, NotFound, ValidationError
from modules.environments.models import Environment, EnvironmentGeneration, Snapshot
from modules.environments.provisioner import PostgresProvisioner
from modules.operations import worker
from modules.operations.models import Operation

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("clean_cluster")]


def sql(ref, *statements):
    with connect_as(db_of(ref)) as conn:
        out = None
        for text in statements:
            cur = conn.execute(text)
            out = cur.fetchall() if cur.description else None
        return out


def ready_project():
    user, who = student()
    ref = commands.open_project_environment(who, offering(), uuid4(), "postgresql")
    run_provision(ref, ref.generation)
    return user, who, queries.get(who, ref.uuid)


def drop_retired():
    """Воркер выполняет поставленные удаления прежних поколений."""
    for op in Operation.objects.filter(kind="environments.drop", status="queued"):
        worker.execute(op.uuid)


def checkpoint(who, ref):
    token = uuid4()
    commands.freeze(who, ref.uuid, ref.generation, token)
    try:
        return commands.snapshot(who, ref.uuid, token)
    finally:
        commands.unfreeze(who, ref.uuid, token)


def with_checkpoint():
    _, who, ref = ready_project()
    sql(ref, "CREATE TABLE t (id int)", "INSERT INTO t VALUES (1)")
    snap = checkpoint(who, ref)
    sql(ref, "INSERT INTO t VALUES (2), (3)")
    return who, ref, snap


def rows(ref):
    return sql(ref, "SELECT count(*) FROM t")[0][0]


def test_restore_returns_the_checkpoint_data_in_a_new_generation():
    who, ref, snap = with_checkpoint()

    moved = commands.restore_project(who, ref.uuid, snap.uuid)
    run_provision(moved, moved.generation)

    now = queries.get(who, ref.uuid)
    assert (moved.generation, now.status) == (2, "ready")
    assert rows(now) == 1


def test_the_checkpoint_can_be_restored_again():
    who, ref, snap = with_checkpoint()
    first = commands.restore_project(who, ref.uuid, snap.uuid)
    run_provision(first, first.generation)
    sql(first, "INSERT INTO t VALUES (9)")

    second = commands.restore_project(who, ref.uuid, snap.uuid)
    run_provision(second, second.generation)

    assert (second.generation, rows(queries.get(who, ref.uuid))) == (3, 1)


def test_the_previous_generation_lives_until_the_new_one_is_ready():
    who, ref, snap = with_checkpoint()
    old = db_of(ref)

    moved = commands.restore_project(who, ref.uuid, snap.uuid)
    assert old in db_names()
    assert Environment.objects.get().status == "resetting"
    run_provision(moved, moved.generation)
    drop_retired()

    assert old not in db_names()


def test_a_missing_snapshot_is_refused_before_the_switch():
    who, ref, snap = with_checkpoint()
    row = Snapshot.objects.get(uuid=snap.uuid)
    with prov.control() as conn:
        prov._drop_database(conn, row.db_name)

    with pytest.raises(Conflict):
        commands.restore_project(who, ref.uuid, snap.uuid)

    env = Environment.objects.get()
    assert (env.current_generation, env.status) == (1, "ready")
    assert EnvironmentGeneration.objects.count() == 1
    assert rows(ref) == 3


def test_a_failed_build_keeps_the_previous_database_and_a_retry_restores(monkeypatch):
    who, ref, snap = with_checkpoint()
    old = db_of(ref)
    moved = commands.restore_project(who, ref.uuid, snap.uuid)
    gen = EnvironmentGeneration.objects.get(environment__uuid=ref.uuid, number=moved.generation)

    def broken(self, source, name):
        raise RuntimeError("restore failed")

    with monkeypatch.context() as patch:
        patch.setattr(PostgresProvisioner, "restore", broken)
        with pytest.raises(Exception):  # noqa: B017, PT011 - сбой сборки нового поколения
            provisioning.provision(SimpleNamespace(key=f"provision:{gen.uuid}"), attempt=provisioning.MAX_ATTEMPTS)
    assert Environment.objects.get().status == "failed"
    assert old in db_names()

    again = commands.restore_project(who, ref.uuid, snap.uuid)
    run_provision(again, again.generation)

    assert rows(queries.get(who, ref.uuid)) == 1


def test_only_a_project_environment_is_restored():
    user, who = student()
    practice = commands.ensure(who, user.uuid, offering(), "practice", uuid4(), make_template().uuid)
    run_provision(practice, practice.generation)
    snap = checkpoint(who, queries.get(who, practice.uuid))

    with pytest.raises(ValidationError):
        commands.restore_project(who, practice.uuid, snap.uuid)


def test_foreign_and_unknown_snapshots_and_owners_are_refused_alike():
    who, ref, snap = with_checkpoint()
    _, other, other_ref = ready_project()
    other_snap = checkpoint(other, other_ref)

    for actor, env, target in (
        (other, ref.uuid, snap.uuid),
        (who, ref.uuid, other_snap.uuid),
        (who, ref.uuid, uuid4()),
        (who, uuid4(), snap.uuid),
    ):
        with pytest.raises(NotFound):
            commands.restore_project(actor, env, target)
    assert Environment.objects.filter(current_generation=1).count() == 2


def test_a_frozen_or_busy_environment_is_not_restored():
    who, ref, snap = with_checkpoint()
    token = uuid4()
    commands.freeze(who, ref.uuid, ref.generation, token)

    with pytest.raises(Conflict):
        commands.restore_project(who, ref.uuid, snap.uuid)
    commands.unfreeze(who, ref.uuid, token)

    commands.restore_project(who, ref.uuid, snap.uuid)
    with transaction.atomic(), pytest.raises(Conflict):
        commands.restore_project(who, ref.uuid, snap.uuid)
    assert Environment.objects.get().current_generation == 2


def test_a_big_project_is_restored_although_the_copy_size_differs_from_the_source():
    _, who, ref = ready_project()
    sql(ref, *[f"CREATE TABLE t{i} (id serial PRIMARY KEY, v text, w int)" for i in range(50)])
    sql(ref, *[f"CREATE INDEX ON t{i} (w)" for i in range(50)], "CREATE TABLE t (id int)")
    snap = checkpoint(who, ref)

    moved = commands.restore_project(who, ref.uuid, snap.uuid)
    run_provision(moved, moved.generation)

    assert queries.get(who, ref.uuid).status == "ready"


def test_a_late_delivery_for_the_old_generation_does_not_drop_its_database():
    who, ref, snap = with_checkpoint()
    old = EnvironmentGeneration.objects.get(environment__uuid=ref.uuid, number=1)
    commands.restore_project(who, ref.uuid, snap.uuid)

    provisioning.provision(SimpleNamespace(key=f"provision:{old.uuid}"))

    assert old.db_name in db_names()


def test_a_project_is_not_reset_to_the_template_after_a_failed_restore(monkeypatch):
    who, ref, snap = with_checkpoint()
    moved = commands.restore_project(who, ref.uuid, snap.uuid)
    gen = EnvironmentGeneration.objects.get(environment__uuid=ref.uuid, number=moved.generation)
    monkeypatch.setattr(PostgresProvisioner, "restore", lambda self, source, name: 1 / 0)
    with pytest.raises(Exception):  # noqa: B017, PT011 - сбой сборки нового поколения
        provisioning.provision(SimpleNamespace(key=f"provision:{gen.uuid}"), attempt=provisioning.MAX_ATTEMPTS)

    with pytest.raises(ValidationError):
        commands.reset(who, ref.uuid, moved.generation, TEMPLATE)

    assert EnvironmentGeneration.objects.count() == 2
