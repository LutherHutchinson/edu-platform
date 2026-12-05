"""Чужие и свои незакоммиченные транзакции, политики в лимите, занятая очередь передач."""

import contextlib

import cluster
import ledger
import psycopg
import pytest
import snapshot
import submit
from conftest import Background, assert_clean_failure, db_exists, leftovers, make_log, run_sql, student

POLICIES = (
    "DO $$ BEGIN FOR i IN 1..2100 LOOP EXECUTE format('CREATE POLICY p%s ON agro.field USING (true)', i);"
    " END LOOP; END $$"
)


def uncommitted(env, statement):
    conn = student(env, autocommit=False)
    conn.execute("SET idle_in_transaction_session_timeout = 0")
    conn.execute(statement)
    return conn


def lock_database(pg, victim):
    """Чужой студент настраивает свою роль для базы жертвы и не коммитит; прав на базу не нужно."""
    other = pg.create_env()
    return uncommitted(other, f"ALTER ROLE {other.role} IN DATABASE {victim} SET work_mem = '1MB'")


def lock_own_role(env):
    # пароль тот же: после коммита сценарий входит под прежними данными
    return uncommitted(env, f"ALTER ROLE {env.role} PASSWORD '{env.password}'")


def completed(call, conn):
    run = Background(call)
    run.join(40)
    hung = run.is_alive()
    if hung:
        # откат отпускает зависший вызов, иначе он помешает следующим тестам
        conn.rollback()
        run.wait()
    assert not hung, "call waits for a foreign transaction"
    assert run.error is None
    return run.result


def assert_terminated(conn):
    with pytest.raises(psycopg.OperationalError):
        conn.execute("SELECT 1")
    conn.close()


def assert_nobody_waits():
    query = "SELECT left(query, 60) FROM pg_stat_activity WHERE wait_event_type = 'Lock'"
    with cluster.admin() as conn:
        assert conn.execute(query).fetchall() == []


def test_p1_foreign_lock_does_not_stop_submission(pg, send, copy_of, work):
    conn = lock_database(pg, work.env.db)
    assert completed(lambda: send(work), conn) == "succeeded"
    assert_terminated(conn)
    run_sql(work.env, "SELECT 1")
    copy_of(work)
    assert_nobody_waits()


def test_p1_foreign_lock_does_not_stop_reset(pg, reset, work):
    conn = lock_database(pg, work.env.db)
    new = completed(lambda: reset(work, 1), conn)
    assert_terminated(conn)
    assert not db_exists(work.env.db)
    run_sql(new, "SELECT 1")
    assert_nobody_waits()


def test_p1_foreign_lock_does_not_stop_archive(pg, archive, reopen, work):
    conn = lock_database(pg, work.env.db)
    snap = completed(lambda: archive(work), conn)
    assert_terminated(conn)
    run_sql(reopen(work, snap), "SELECT 1")
    assert_nobody_waits()


def test_p1_foreign_lock_on_snapshot_does_not_stop_cleanup(pg, work):
    submit.cleanup(pg)
    before = leftovers()
    snap = submit.take(pg, work.env.db)
    conn = lock_database(pg, snap)
    completed(lambda: submit.cleanup(pg), conn)
    assert_terminated(conn)
    assert {name for _, name in leftovers() - before if name == snap} == set()


def test_p1_platform_session_is_not_terminated(pg, send, work):
    with cluster.admin() as holder:
        holder.autocommit = False
        holder.execute(f"ALTER ROLE platform_app IN DATABASE {work.env.db} SET work_mem = '1MB'")
        run = Background(lambda: send(work))
        run.join(40)
        hung = run.is_alive()
        holder.execute("SELECT 1")
        # таймаут на сервере: ждущих backend после отказа не остаётся
        with contextlib.suppress(AssertionError):
            assert_nobody_waits()
        waiting = holder.execute("SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock'").fetchone()
        holder.rollback()
    run.wait(60)
    assert not hung
    submit.recover(pg)
    assert waiting == (0,)
    run_sql(work.env, "SELECT 1")


def test_p2_1_own_uncommitted_role_change_gives_session_open(pg, deliver, work, caplog):
    make_log(work.env)
    op = submit.accept(pg, work.attempt, "k1")
    conn = lock_own_role(work.env)
    conn.execute("INSERT INTO agro.log VALUES (1)")
    assert completed(lambda: deliver(op), conn) == "failed"
    assert "session_open" in caplog.text
    conn.commit()
    conn.close()
    assert_clean_failure(work)
    with cluster.admin(work.env.db) as admin:
        assert admin.execute("SELECT count(*) FROM agro.log").fetchone() == (1,)


def test_p2_1_own_uncommitted_role_change_does_not_stop_reset(pg, reset, work):
    conn = lock_own_role(work.env)
    new = completed(lambda: reset(work, 1), conn)
    assert_terminated(conn)
    run_sql(new, "SELECT 1")


def test_p2_1_own_uncommitted_role_change_does_not_stop_archive(archive, reopen, work):
    conn = lock_own_role(work.env)
    snap = completed(lambda: archive(work), conn)
    assert_terminated(conn)
    run_sql(reopen(work, snap), "SELECT 1")


def test_p2_2_policies_count_towards_object_limit(pg, send, work, caplog):
    run_sql(work.env, "ALTER TABLE agro.field ENABLE ROW LEVEL SECURITY", POLICIES)
    submit.cleanup(pg)
    before = leftovers()
    assert send(work) == "failed"
    assert "too many objects" in caplog.text
    assert leftovers() == before
    assert_clean_failure(work)


@contextlib.contextmanager
def busy_queue(monkeypatch):
    monkeypatch.setattr(snapshot, "QUEUE_TIMEOUT", 0.2)
    with ledger.try_lock("reassign:0") as first, ledger.try_lock("reassign:1") as second:
        assert first and second
        yield


def test_p2_2_busy_queue_does_not_fail_submission(pg, deliver, work, monkeypatch):
    op = submit.accept(pg, work.attempt, "k1")
    with busy_queue(monkeypatch):
        with pytest.raises(snapshot.QueueBusy):
            deliver(op)
    assert ledger.rows("SELECT status FROM operation WHERE id = %s", op) == [("running",)]
    assert deliver(op) == "succeeded"


def test_p2_2_busy_queue_keeps_archived_database(archive, work, monkeypatch):
    with busy_queue(monkeypatch):
        with pytest.raises(snapshot.QueueBusy):
            archive(work)
    assert db_exists(work.env.db)
    run_sql(work.env, "SELECT 1")
