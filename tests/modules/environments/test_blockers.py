import time
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from cluster_support import (  # noqa: F401
    Background,
    backend_event,
    clean_cluster,
    connect_as,
    db_names,
    db_of,
    disconnect,
    make_ready,
    not_reading,
    prov,
)
from django.conf import settings
from django.db import DatabaseError

from modules.audit.models import AuditEvent
from modules.environments import blockers, commands
from modules.environments.exceptions import SessionOpen, Unavailable
from modules.environments.models import Snapshot

pytestmark = [pytest.mark.usefixtures("committed", "clean_cluster")]

LIMIT = 40


def completed(call, conn):
    run = Background(call)
    run.join(LIMIT)
    hung = run.is_alive()
    if hung:
        # разрыв сокета отпускает зависший вызов, иначе он помешает следующим тестам
        disconnect(conn)
        run.wait(120)
    assert not hung, "call waits for a client that does not read"
    assert run.error is None, run.error
    return run.result


def gone(pid):
    deadline = time.monotonic() + 5
    while backend_event(pid):
        assert time.monotonic() < deadline, "stalled backend is alive"
        time.sleep(0.1)


def uncommitted(db, statement):
    conn = connect_as(db)
    conn.execute("SET idle_in_transaction_session_timeout = 0")
    conn.execute(statement)
    return conn


def terminated(conn):
    with pytest.raises(psycopg.OperationalError):
        conn.execute("SELECT 1")
    conn.close()


@pytest.fixture
def stalled():
    _, _, other = make_ready()
    with not_reading(connect_as(db_of(other))) as conn:
        yield conn


# F-SNP-10, P1
def test_stalled_client_does_not_stop_dropping_a_database(stalled):
    _, _, victim = make_ready()
    db = db_of(victim)

    completed(lambda: prov.drop(db), stalled)

    gone(stalled.info.backend_pid)
    assert db not in db_names()


# F-SNP-10
@pytest.mark.parametrize("error", [psycopg.OperationalError("injected"), KeyError("injected")])
def test_watcher_error_does_not_stop_dropping(stalled, monkeypatch, error):
    import sys

    _, _, victim = make_ready()
    failures = []
    real = type(prov).control

    def flaky(self, *args, **kw):
        if not failures and sys._getframe(1).f_code.co_name == "_watch_blockers":
            failures.append(True)
            raise error
        return real(self, *args, **kw)

    monkeypatch.setattr(type(prov), "control", flaky)

    completed(lambda: prov.drop(db_of(victim)), stalled)

    assert failures


def test_other_sessions_survive_while_a_stalled_client_is_cut(stalled):
    _, _, victim = make_ready()
    _, _, bystander = make_ready()
    with connect_as(db_of(bystander)) as conn:
        conn.execute("SELECT 1")

        completed(lambda: prov.drop(db_of(victim)), stalled)

        assert conn.execute("SELECT 1").fetchone() == (1,)


def test_stalled_platform_client_is_not_terminated():
    _, _, victim = make_ready()
    db = db_of(victim)
    with prov.control() as platform, not_reading(platform) as conn:
        run = Background(lambda: prov.drop(db))
        run.join(10)
        seen = backend_event(conn.info.backend_pid)
        # на linux shutdown сокета не шлёт RST, пока открыт исходный дескриптор: backend так и висит на ClientWrite
        conn.close()
        run.wait(120)

    assert seen == ("ClientWrite",)
    assert run.error is None


# F-SNP-10
def test_foreign_uncommitted_lock_does_not_stop_the_snapshot():
    _, who, victim = make_ready()
    _, _, other = make_ready()
    victim_db, other_db = db_of(victim), db_of(other)
    lock = uncommitted(other_db, f"ALTER ROLE {other_db} IN DATABASE {victim_db} SET work_mem = '1MB'")
    token = uuid4()
    commands.freeze(who, victim.uuid, 1, token)

    snap = completed(lambda: commands.snapshot(who, victim.uuid, token), lock)

    assert Snapshot.objects.get(uuid=snap.uuid).status == "ready"
    terminated(lock)


# F-SNP-05, P2-1, AC-009-22
def test_own_uncommitted_role_change_fails_the_freeze_without_hanging_it():
    _, who, ref = make_ready()
    db = db_of(ref)
    lock = uncommitted(db, f"ALTER ROLE {db} SET work_mem = '2MB'")

    run = Background(lambda: commands.freeze(who, ref.uuid, 1, uuid4()))
    run.join(LIMIT)

    assert not run.is_alive() and isinstance(run.error, SessionOpen), run.error
    assert lock.execute("SELECT 1").fetchone() == (1,)
    lock.close()


# WORK-CR-004: обрыв сессии другого студента допустим только с записью в аудит
def test_terminated_foreign_session_is_audited():
    _, who, victim = make_ready()
    _, _, other = make_ready()
    victim_db, other_db = db_of(victim), db_of(other)
    lock = uncommitted(other_db, f"ALTER ROLE {other_db} IN DATABASE {victim_db} SET work_mem = '1MB'")
    token = uuid4()
    commands.freeze(who, victim.uuid, 1, token)

    completed(lambda: commands.snapshot(who, victim.uuid, token), lock)

    event = AuditEvent.objects.get(action="environment.session_terminated")
    assert (event.object_uuid, event.actor_uuid, event.reason) == (other.uuid, None, "holds a lock")
    assert event.data == {"generation": 1}
    lock.close()


def audited():
    return AuditEvent.objects.filter(action="environment.session_terminated").count()


def test_a_session_is_audited_once_and_only_if_it_was_signalled():
    _, _, ref = make_ready()
    db = db_of(ref)
    lock = uncommitted(db, "SELECT 1")
    pid = lock.info.backend_pid

    with connect_as(db, autocommit=True) as gone:
        missing = gone.info.backend_pid
    time.sleep(0.5)

    ended = set()
    with prov.control(unblock=False) as conn:
        blockers._terminate_all(conn, [(missing, db)], "holds a lock", ended)
        assert audited() == 0
        blockers._terminate_all(conn, [(pid, db)], "holds a lock", ended)
        blockers._terminate_all(conn, [(pid, db)], "holds a lock", ended)

    assert audited() == 1
    terminated(lock)


def recorded(monkeypatch):
    """Порядок сигналов и записей аудита; настоящий backend умирает раньше второго прохода."""
    events = []

    def execute(query, params):
        events.append(("signal", params[0]))
        return SimpleNamespace(fetchone=lambda: (True,))

    monkeypatch.setattr(blockers, "_audit", lambda role, reason: events.append(("audit", role)))
    return SimpleNamespace(execute=execute), events


def test_a_backend_that_outlives_the_signal_is_audited_once(monkeypatch):
    conn, events = recorded(monkeypatch)
    ended = set()

    blockers._terminate_all(conn, [(1, "env_a")], "holds a lock", ended)
    blockers._terminate_all(conn, [(1, "env_a")], "holds a lock", ended)

    assert events == [("signal", 1), ("audit", "env_a"), ("signal", 1)]


def test_the_audit_waits_until_every_session_is_signalled(monkeypatch):
    conn, events = recorded(monkeypatch)

    blockers._terminate_all(conn, [(1, "env_a"), (2, "env_b")], "holds a lock", set())

    assert events == [("signal", 1), ("signal", 2), ("audit", "env_a"), ("audit", "env_b")]


def test_a_failed_audit_does_not_stop_the_watcher(monkeypatch, caplog):
    _, who, victim = make_ready()
    _, _, other = make_ready()
    victim_db, other_db = db_of(victim), db_of(other)
    lock = uncommitted(other_db, f"ALTER ROLE {other_db} IN DATABASE {victim_db} SET work_mem = '1MB'")
    token = uuid4()
    failed = []

    def record(*args):
        failed.append(True)
        raise DatabaseError("audit is down")

    monkeypatch.setattr(blockers, "audit", SimpleNamespace(record=record))
    # чужую сессию обрывает уже заморозка
    completed(lambda: commands.freeze(who, victim.uuid, 1, token), lock)
    completed(lambda: commands.snapshot(who, victim.uuid, token), lock)

    assert failed and audited() == 0
    # ошибку гасит сам _audit, а не общий перехватчик наблюдателя
    assert "session termination is not audited" in caplog.text
    assert "lock watcher failed" not in caplog.text
    lock.close()


# F-SNP-11, P2
def test_policies_count_towards_the_object_limit():
    _, who, ref = make_ready()
    with connect_as(db_of(ref), autocommit=True) as conn:
        conn.execute(
            "DO $$ BEGIN FOR i IN 1..2100 LOOP EXECUTE format('CREATE POLICY p%s ON field USING (true)', i);"
            " END LOOP; END $$"
        )
    token = uuid4()
    commands.freeze(who, ref.uuid, 1, token)

    from modules.environments.exceptions import ValidationError

    with pytest.raises(ValidationError):
        commands.snapshot(who, ref.uuid, token)

    assert not [n for n in db_names() if n.startswith("snap_")]


# F-SNP-11, P2
def test_busy_transfer_queue_gives_unavailable_and_leaves_nothing(monkeypatch):
    from django.db import connections

    _, who, ref = make_ready()
    monkeypatch.setitem(settings.SNAPSHOTS, "queue_s", 0.5)
    token = uuid4()
    commands.freeze(who, ref.uuid, 1, token)
    holders = connections["default"].copy()
    try:
        with holders.cursor() as cur:
            for i in range(settings.SNAPSHOTS["slots"]):
                cur.execute("SELECT pg_advisory_lock(hashtext(%s))", [f"reassign:{i}"])

        with pytest.raises(Unavailable):
            commands.snapshot(who, ref.uuid, token)

        assert not [n for n in db_names() if n.startswith("snap_")]
    finally:
        with holders.cursor() as cur:
            cur.execute("SELECT pg_advisory_unlock_all()")
        holders.close()
    snap = commands.snapshot(who, ref.uuid, token)
    assert snap.size > 0


# F-SNP-11, P2
def test_slow_ownership_transfer_is_cut_by_its_time_limit(monkeypatch):
    _, who, ref = make_ready()
    monkeypatch.setitem(settings.SNAPSHOTS, "transfer_s", 0.001)
    token = uuid4()
    commands.freeze(who, ref.uuid, 1, token)

    with pytest.raises(Unavailable):
        commands.snapshot(who, ref.uuid, token)

    assert not [n for n in db_names() if n.startswith("snap_")]
    assert Snapshot.objects.get().status == "failed"


def advisory_locks():
    from django.db import connection

    with connection.cursor() as cur:
        cur.execute(
            "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory'"
            " AND database = (SELECT oid FROM pg_database WHERE datname = current_database())"
        )
        return cur.fetchone()[0]


# соединение пула после close живёт дальше вместе с сессионными блокировками
def test_transfer_slot_is_released_after_the_snapshot():
    _, who, ref = make_ready()
    token = uuid4()
    commands.freeze(who, ref.uuid, 1, token)

    commands.snapshot(who, ref.uuid, token)

    assert advisory_locks() == 0
