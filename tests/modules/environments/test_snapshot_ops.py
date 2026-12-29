from datetime import timedelta
from uuid import uuid4

import psycopg
import pytest
from cluster_support import clean_cluster, connect_as, db_names, db_of, make_ready, prov, run_provision  # noqa: F401
from django.conf import settings
from django.utils import timezone
from people import actor

from modules.audit.models import AuditEvent
from modules.environments import commands, maintenance, queries, snapshots
from modules.environments.exceptions import Conflict, NotFound, Unavailable, ValidationError
from modules.environments.models import Environment, EnvironmentGeneration, Snapshot
from modules.environments.provisioner import provisioner
from modules.operations import worker
from modules.operations.contracts import MAX_DELIVERIES
from modules.operations.models import Operation

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("clean_cluster")]


def snaps():
    return {n for n in db_names() if n.startswith("snap_")}


def freeze(who, ref):
    token = uuid4()
    commands.freeze(who, ref.uuid, ref.generation, token)
    return token


def run(op):
    worker.execute(op.uuid)
    return Operation.objects.get(uuid=op.uuid)


def snapshot_roles():
    with prov.control() as conn:
        return conn.execute("SELECT rolname FROM pg_roles WHERE rolname ~ '^snap_'").fetchall()


# F-SNP-09
def test_operation_makes_the_snapshot_and_keeps_the_environment_frozen():
    _, who, ref = make_ready()
    token = freeze(who, ref)

    op = commands.begin_snapshot(who, ref.uuid, token)
    done = run(op)

    snap = Snapshot.objects.get()
    assert (done.status, done.result_ref) == ("succeeded", str(snap.uuid))
    assert (snap.status, queries.snapshot_ref(who, snap.uuid).uuid) == ("ready", snap.uuid)
    assert queries.get(who, ref.uuid).frozen is True


def test_same_token_gives_the_same_operation_and_one_snapshot():
    _, who, ref = make_ready()
    token = freeze(who, ref)

    first = commands.begin_snapshot(who, ref.uuid, token)
    second = commands.begin_snapshot(who, ref.uuid, token)
    run(first)
    run(second)

    assert first.uuid == second.uuid
    assert Snapshot.objects.count() == 1


def test_operation_needs_the_own_freeze_and_the_owner():
    _, who, ref = make_ready()
    token = freeze(who, ref)

    with pytest.raises(Conflict):
        commands.begin_snapshot(who, ref.uuid, uuid4())
    with pytest.raises(NotFound):
        commands.begin_snapshot(actor(user=uuid4()), ref.uuid, token)
    with pytest.raises(ValidationError):
        commands.begin_snapshot(who, ref.uuid, "x")

    assert not Operation.objects.filter(kind="environments.snapshot").exists()


# F-SNP-09, B12
def test_transient_failure_is_repeated_and_leaves_one_snapshot(monkeypatch):
    _, who, ref = make_ready()
    token = freeze(who, ref)
    real = provisioner.take
    calls = []

    def flaky(source, snap):
        calls.append(snap)
        if len(calls) == 1:
            raise psycopg.OperationalError("cluster restarted")
        return real(source, snap)

    monkeypatch.setattr(commands.provisioner, "take", flaky)
    op = commands.begin_snapshot(who, ref.uuid, token)

    assert run(op).status == "unknown"
    assert snaps() == set() and snapshot_roles() == []
    worker.sweep()
    done = run(op)

    assert done.status == "succeeded"
    assert sorted(Snapshot.objects.values_list("status", flat=True)) == ["failed", "ready"]
    assert len(snaps()) == 1


# F-SNP-09, B20
def test_three_failed_deliveries_end_in_a_clean_failure_and_an_open_environment(monkeypatch):
    _, who, ref = make_ready()
    token = freeze(who, ref)

    def broken(source, snap):
        raise psycopg.OperationalError("cluster is gone")

    monkeypatch.setattr(commands.provisioner, "take", broken)
    op = commands.begin_snapshot(who, ref.uuid, token)

    for _ in range(2):
        assert run(op).status == "unknown"
        worker.sweep()
    done = run(op)

    assert (done.status, done.error_code) == ("failed", "snapshot_failed")
    assert set(Snapshot.objects.values_list("status", flat=True)) == {"failed"}
    assert snaps() == set() and snapshot_roles() == []
    assert queries.get(who, ref.uuid).frozen is False
    assert db_of(ref) in db_names()
    with connect_as(db_of(ref)) as conn:
        assert conn.execute("SELECT count(*) FROM field").fetchone() == (1,)


def test_unknown_operation_with_a_ready_snapshot_is_reconciled_without_a_second_copy():
    _, who, ref = make_ready()
    token = freeze(who, ref)
    op = commands.begin_snapshot(who, ref.uuid, token)
    run(op)
    # процесс умер после публикации, но до отметки операции
    Operation.objects.filter(uuid=op.uuid).update(status="unknown", result_ref="")

    worker.sweep()

    done = Operation.objects.get(uuid=op.uuid)
    assert (done.status, done.result_ref) == ("succeeded", str(Snapshot.objects.get().uuid))
    assert Snapshot.objects.count() == 1


# F-SNP-09, B21
def eager(monkeypatch):
    """Брошенной копия считается сразу: срок не меньше суммы лимитов шагов, поэтому они тоже нулевые."""
    for key in ("abandon_s", "queue_s", "transfer_s", "copy_s", "checksum_s"):
        monkeypatch.setitem(settings.SNAPSHOTS, key, 0)


def abandoned_copy(who, ref, token):
    """Состояние после гибели процесса сразу после копирования: строка preparing и база без публикации."""
    env = Environment.objects.get(uuid=ref.uuid)
    name = "snap_" + uuid4().hex[:16]
    row = Snapshot.objects.create(environment=env, generation=1, db_name=name, token=token)
    with prov.control() as conn:
        prov._create_holder(conn, name)
        prov._copy(conn, db_of(ref) + "_frz", name)
    return row


def test_cleanup_abandons_old_unfinished_copies_and_drops_them(monkeypatch):
    _, who, ref = make_ready()
    token = freeze(who, ref)
    row = abandoned_copy(who, ref, token)
    eager(monkeypatch)

    maintenance.cleanup()

    row.refresh_from_db()
    assert row.status == "abandoned"
    assert row.db_name not in db_names() and snapshot_roles() == []


def test_cleanup_keeps_fresh_unfinished_and_ready_snapshots(monkeypatch):
    _, who, ref = make_ready()
    token = freeze(who, ref)
    fresh = abandoned_copy(who, ref, token)
    commands.unfreeze(who, ref.uuid, token)
    ready_token = freeze(who, ref)
    ready = commands.snapshot(who, ref.uuid, ready_token)

    maintenance.cleanup()

    fresh.refresh_from_db()
    assert fresh.status == "preparing" and fresh.db_name in db_names()
    assert Snapshot.objects.get(uuid=ready.uuid).status == "ready"
    assert len(snaps()) == 2


def test_cleanup_drops_a_copy_left_by_a_failed_snapshot(monkeypatch):
    _, who, ref = make_ready()
    token = freeze(who, ref)
    row = abandoned_copy(who, ref, token)
    Snapshot.objects.filter(pk=row.pk).update(status="failed")

    maintenance.cleanup()

    assert row.db_name not in db_names()
    assert Snapshot.objects.get(pk=row.pk).status == "failed"


def test_cleanup_is_repeatable(monkeypatch):
    _, who, ref = make_ready()
    token = freeze(who, ref)
    abandoned_copy(who, ref, token)
    eager(monkeypatch)

    maintenance.cleanup()
    maintenance.cleanup()

    assert snaps() == set()


# F-SNP-09, B21
def old(ref):
    Environment.objects.filter(uuid=ref.uuid).update(frozen_at=timezone.now() - timedelta(hours=2))


def test_recover_unfreezes_an_environment_nobody_is_working_on():
    _, who, ref = make_ready()
    freeze(who, ref)
    old(ref)

    maintenance.recover()

    assert queries.get(who, ref.uuid).frozen is False
    with connect_as(db_of(ref)) as conn:
        assert conn.execute("SELECT count(*) FROM field").fetchone() == (1,)
    events = AuditEvent.objects.filter(action="environment.unfrozen")
    assert events.count() == 1 and db_of(ref) not in repr(list(events.values()))


def test_recover_keeps_a_recent_freeze_and_a_freeze_with_an_unfinished_copy():
    _, who, young = make_ready()
    freeze(who, young)
    _, who3, copying = make_ready()
    token3 = freeze(who3, copying)
    abandoned_copy(who3, copying, token3)
    old(copying)

    maintenance.recover()

    assert queries.get(who, young.uuid).frozen is True
    assert queries.get(who3, copying.uuid).frozen is True


def test_recover_repeats_an_unfreeze_that_was_lost_after_the_cluster_step():
    _, who, ref = make_ready()
    freeze(who, ref)
    prov.unfreeze(db_of(ref))
    old(ref)

    maintenance.recover()

    assert queries.get(who, ref.uuid).frozen is False


def test_recover_lets_a_stale_snapshot_operation_finish_as_failed():
    _, who, ref = make_ready()
    token = freeze(who, ref)
    op = commands.begin_snapshot(who, ref.uuid, token)
    Operation.objects.filter(uuid=op.uuid).update(status="failed")
    old(ref)

    maintenance.recover()

    assert queries.get(who, ref.uuid).frozen is False


# F-SNP-09, B22
def test_partial_drop_on_reset_keeps_the_new_generation_working_and_is_repeated(monkeypatch):
    _, who, ref = make_ready()
    new = commands.reset(who, ref.uuid, 1, "template")
    run_provision(new, 2)
    old_name = db_of(ref, 1)
    real = provisioner.drop
    calls = []

    def half(name):
        calls.append(name)
        if len(calls) == 1:
            real(name)
            raise psycopg.OperationalError("connection lost before the answer")
        return real(name)

    monkeypatch.setattr(provisioner, "drop", half)
    gen = EnvironmentGeneration.objects.get(environment__uuid=ref.uuid, number=1)
    op = Operation.objects.get(kind="environments.drop", idempotency_key=f"drop:{gen.uuid}")

    assert run(op).status == "unknown"
    assert queries.get(who, ref.uuid).status == "ready"
    with connect_as(db_of(new, 2)) as conn:
        assert conn.execute("SELECT 1").fetchone() == (1,)
    worker.sweep()
    # сверка видит, что базы уже нет, и закрывает операцию без второго запуска
    worker.sweep()

    assert old_name not in db_names()
    assert Operation.objects.get(uuid=op.uuid).status == "succeeded"


# P1-1 ревью
def test_retry_after_a_crash_after_the_copy_still_makes_the_snapshot():
    _, who, ref = make_ready()
    token = freeze(who, ref)
    leftover = abandoned_copy(who, ref, token)
    op = commands.begin_snapshot(who, ref.uuid, token)

    done = run(op)

    assert done.status == "succeeded"
    leftover.refresh_from_db()
    assert leftover.status == "abandoned" and leftover.db_name not in db_names()
    assert Snapshot.objects.get(uuid=done.result_ref).status == "ready"
    assert queries.get(who, ref.uuid).frozen is True


def test_failure_while_publishing_marks_the_snapshot_failed_and_a_retry_succeeds(monkeypatch):
    _, who, ref = make_ready()
    token = freeze(who, ref)
    real = snapshots.audit.record
    calls = []

    def broken(*args, **kwargs):
        calls.append(args[1])
        if args[1] == "environment.snapshot_created" and len(calls) == 1:
            raise RuntimeError("audit is down")
        return real(*args, **kwargs)

    monkeypatch.setattr(snapshots.audit, "record", broken)

    with pytest.raises(Unavailable):
        commands.snapshot(who, ref.uuid, token)

    assert [s.status for s in Snapshot.objects.all()] == ["failed"]
    assert snaps() == set() and snapshot_roles() == []
    assert commands.snapshot(who, ref.uuid, token).size > 0


# P2-2 ревью
def test_abandoned_row_is_never_published_as_ready(monkeypatch):
    _, who, ref = make_ready()
    token = freeze(who, ref)
    real = commands.provisioner.take

    def take_then_cleanup_wins(source, snap):
        size = real(source, snap)
        Snapshot.objects.filter(db_name=snap).update(status="abandoned")
        return size

    monkeypatch.setattr(commands.provisioner, "take", take_then_cleanup_wins)

    with pytest.raises(Unavailable):
        commands.snapshot(who, ref.uuid, token)

    assert [s.status for s in Snapshot.objects.all()] == ["abandoned"]
    assert snaps() == set()


# P1-2 ревью
def test_cleanup_gives_the_source_database_back_after_an_interrupted_transfer(monkeypatch):
    _, who, ref = make_ready()
    token = freeze(who, ref)
    row = abandoned_copy(who, ref, token)
    role = db_of(ref)
    # гибель процесса внутри передачи владения: исходная база осталась у держателя
    prov._reassign(row.db_name, role, row.db_name)
    eager(monkeypatch)
    old(ref)

    maintenance.cleanup()
    maintenance.recover()

    row.refresh_from_db()
    assert row.status == "abandoned" and snapshot_roles() == []
    assert admin_owner(db_of(ref)) == db_of(ref)
    assert queries.get(who, ref.uuid).frozen is False
    with connect_as(db_of(ref)) as conn:
        assert conn.execute("SELECT count(*) FROM field").fetchone() == (1,)


def admin_owner(db):
    with prov.control() as conn:
        query = "SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname = %s"
        return conn.execute(query, [db]).fetchone()[0]


# P2-1 ревью
def test_cleanup_cutoff_is_not_shorter_than_the_steps_of_a_snapshot(monkeypatch):
    _, who, ref = make_ready()
    token = freeze(who, ref)
    row = abandoned_copy(who, ref, token)
    monkeypatch.setitem(settings.SNAPSHOTS, "abandon_s", 0)

    maintenance.cleanup()

    row.refresh_from_db()
    assert row.status == "preparing"


def test_a_snapshot_that_keeps_killing_the_worker_gives_up_and_unfreezes():
    _, who, ref = make_ready()
    token = freeze(who, ref)
    op = commands.begin_snapshot(who, ref.uuid, token)
    Operation.objects.filter(uuid=op.uuid).update(attempts=MAX_DELIVERIES)

    done = run(op)

    assert (done.status, done.error_code) == ("failed", "snapshot_failed")
    assert Snapshot.objects.count() == 0 and queries.get(who, ref.uuid).frozen is False


def failed_copy(who, ref):
    row = abandoned_copy(who, ref, freeze(who, ref))
    Snapshot.objects.filter(pk=row.pk).update(status="failed")
    return row


def test_cleanup_does_not_touch_copies_that_are_already_gone(monkeypatch):
    _, who, ref = make_ready()
    row = failed_copy(who, ref)
    prov.drop(row.db_name)
    monkeypatch.setattr(snapshots.provisioner, "drop", lambda name: pytest.fail("nothing is left to drop"))

    maintenance.cleanup()


def test_cleanup_drops_a_role_left_without_its_database():
    _, who, ref = make_ready()
    row = failed_copy(who, ref)
    with prov.control() as conn:
        conn.execute(psycopg.sql.SQL("DROP DATABASE {} WITH (FORCE)").format(psycopg.sql.Identifier(row.db_name)))

    maintenance.cleanup()

    assert snapshot_roles() == []


def test_maintenance_log_names_the_environment_and_not_the_database(monkeypatch, caplog):
    _, who, ref = make_ready()
    row = failed_copy(who, ref)

    def broken(name):
        raise psycopg.OperationalError(f"cannot drop {name}")

    monkeypatch.setattr(snapshots.provisioner, "drop", broken)

    maintenance.cleanup()

    assert str(ref.uuid) in caplog.text and "OperationalError" in caplog.text
    assert row.db_name not in caplog.text
