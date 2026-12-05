"""Воспроизведение P2 повторного ревью редакции 2."""

import threading
import time

import cluster
import ledger
import pytest
import snapshot
import submit
from conftest import Background, assert_clean_failure, db_exists, leftovers, role_row, run_sql, student

VIEWS = "DO $$ BEGIN FOR i IN 1..{} LOOP EXECUTE format('CREATE VIEW agro.v%s AS SELECT 1 AS n', i); END LOOP; END $$"
LARGE_OBJECTS = "SELECT count(lo_create(0)) FROM generate_series(1, 3000)"


def hostile_grant(pg, victim):
    """Чужой студент выдаёт права роли жертвы и не коммитит."""
    other = pg.create_env()
    conn = student(other, autocommit=False)
    conn.execute("SET idle_in_transaction_session_timeout = 0")
    conn.execute(f"GRANT SELECT ON agro.field TO {victim}")
    return conn


def finished(call, conn):
    run = Background(call)
    run.join(30)
    hung = run.is_alive()
    # откат отпускает зависший вызов, иначе он помешает следующим тестам
    conn.rollback()
    conn.close()
    run.wait()
    assert not hung, "call waits for a foreign transaction"
    assert run.error is None
    return run.result


@pytest.mark.parametrize("submitted", [False, True])
def test_n2_uncommitted_foreign_grant_does_not_hang_reset(pg, send, reset, work, submitted):
    if submitted:
        assert send(work) == "succeeded"
    conn = hostile_grant(pg, work.env.role)
    new = finished(lambda: reset(work, 1), conn)
    assert not db_exists(work.env.db)
    assert ledger.environment(work.name) == (new.db, 2)
    assert role_row(work.env.role)[0] is False
    run_sql(new, "SELECT 1")


def test_n2_uncommitted_foreign_grant_does_not_hang_archive(pg, archive, reopen, work):
    conn = hostile_grant(pg, work.env.role)
    snap = finished(lambda: archive(work), conn)
    assert not db_exists(work.env.db)
    assert role_row(work.env.role)[0] is False
    assert ledger.rows("SELECT frozen_by FROM environment WHERE name = %s", work.name) == [(None,)]
    run_sql(reopen(work, snap), "SELECT 1")


def test_n1_too_many_objects_fail_submission(pg, send, work, caplog):
    run_sql(work.env, VIEWS.format(2100))
    submit.cleanup(pg)
    before = leftovers()
    assert send(work) == "failed"
    assert "too many objects" in caplog.text
    assert leftovers() == before
    assert_clean_failure(work)


def test_n1_too_many_objects_keep_archived_database(archive, work):
    run_sql(work.env, VIEWS.format(2100))
    with pytest.raises(snapshot.CopyFailed, match="too many objects"):
        archive(work)
    assert db_exists(work.env.db)
    run_sql(work.env, "SELECT 1")


def test_n1_snapshot_near_limit_restores_in_parallel(send, copy_of, work):
    run_sql(work.env, VIEWS.format(1900))
    assert send(work) == "succeeded"
    copies = [Background(lambda: copy_of(work)) for _ in range(8)]
    assert [c.wait(180).error for c in copies] == [None] * 8


def test_n1_large_objects_do_not_count(send, copy_of, work):
    run_sql(work.env, LARGE_OBJECTS)
    assert send(work) == "succeeded"
    query = "SELECT count(*) FROM pg_largeobject_metadata"
    with cluster.admin(copy_of(work).db) as conn:
        assert conn.execute(query).fetchone() == (3000,)


def test_n1_ownership_transfers_are_limited(send, copy_of, work, monkeypatch):
    assert send(work) == "succeeded"
    original = snapshot._move_policies
    lock = threading.Lock()
    running, peak = [0], [0]

    def slow(*args):
        with lock:
            running[0] += 1
            peak[0] = max(peak[0], running[0])
        time.sleep(0.5)
        try:
            original(*args)
        finally:
            with lock:
                running[0] -= 1

    monkeypatch.setattr(snapshot, "_move_policies", slow)
    copies = [Background(lambda: copy_of(work)) for _ in range(6)]
    assert [c.wait(90).error for c in copies] == [None] * 6
    assert peak[0] == 2
