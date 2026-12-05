"""Воспроизведение замечаний P1 и P2 итогового ревью редакции 2."""

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import cluster
import ledger
import psycopg
import pytest
import snapshot
import submit
from conftest import (
    Background,
    Work,
    assert_clean_failure,
    db_exists,
    fingerprint,
    leftovers,
    log_count,
    make_log,
    role_row,
    run_sql,
    spy,
    student,
)
from test_copy import kill_worker
from test_final_review import drop_operation_lock

ROOT = Path(__file__).parent.parent

OWN_POLICY = [
    "ALTER TABLE agro.field ENABLE ROW LEVEL SECURITY",
    "ALTER TABLE agro.field FORCE ROW LEVEL SECURITY",
    "CREATE POLICY own_small ON agro.field TO CURRENT_USER USING (id <= 5)",
]
RIGHTS = {
    "own_policy": OWN_POLICY,
    "mixed_policy": [
        "ALTER TABLE agro.field ENABLE ROW LEVEL SECURITY",
        "CREATE POLICY two ON agro.field TO CURRENT_USER, pg_monitor USING (id <= 3)",
    ],
    "policy_in_revoked_schema": [*OWN_POLICY, "REVOKE ALL ON SCHEMA agro FROM CURRENT_USER"],
    "revoked_schema": ["REVOKE ALL ON SCHEMA agro FROM CURRENT_USER"],
    "default_privileges": [
        "ALTER DEFAULT PRIVILEGES REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC",
        "ALTER DEFAULT PRIVILEGES IN SCHEMA agro GRANT SELECT ON TABLES TO PUBLIC",
        "ALTER DEFAULT PRIVILEGES REVOKE INSERT ON TABLES FROM CURRENT_USER",
        "ALTER DEFAULT PRIVILEGES GRANT USAGE ON SEQUENCES TO pg_monitor WITH GRANT OPTION",
    ],
}


@pytest.mark.parametrize("kind", RIGHTS)
def test_p1_1_rights_survive_snapshot_restore_and_reset(send, copy_of, reset, work, kind):
    run_sql(work.env, *RIGHTS[kind])
    before = fingerprint(work.env.db)
    assert send(work) == "succeeded"
    assert fingerprint(work.env.db) == before
    assert fingerprint(copy_of(work).db) == before
    assert fingerprint(reset(work, 1).db) == before


def test_p1_1_owner_sees_the_same_rows_in_copy(send, copy_of, work):
    run_sql(work.env, *OWN_POLICY)
    assert send(work) == "succeeded"
    assert run_sql(copy_of(work), "SELECT count(*) FROM agro.field") == [(5,)]


UNLOGGED = {
    "table": "CREATE UNLOGGED TABLE agro.fast (n int)",
    "sequence": "CREATE UNLOGGED SEQUENCE agro.fast",
}


@pytest.mark.parametrize("kind", UNLOGGED)
def test_p1_2_unlogged_relation_fails_submission(pg, send, work, caplog, kind):
    run_sql(work.env, UNLOGGED[kind])
    submit.cleanup(pg)
    before = leftovers()
    assert send(work) == "failed"
    assert "unlogged" in caplog.text
    assert leftovers() == before
    assert_clean_failure(work)


def test_p1_2_unlogged_relation_keeps_archived_database(archive, work):
    run_sql(work.env, UNLOGGED["table"])
    with pytest.raises(snapshot.CopyFailed, match="unlogged"):
        archive(work)
    assert db_exists(work.env.db)
    run_sql(work.env, "SELECT 1")


COPYING = "SELECT 1 FROM pg_stat_activity WHERE state = 'active' AND query LIKE 'CREATE DATABASE%'"


def wait_copying(conn, expected, timeout=15):
    deadline = time.monotonic() + timeout
    while bool(conn.execute(COPYING).fetchone()) is not expected:
        assert time.monotonic() < deadline, f"copy running is not {expected}"
        time.sleep(0.05)


def test_p2_1_kill_while_server_is_copying_leaves_nothing(pg, work):
    submit.cleanup(pg)
    before = leftovers()
    env = os.environ | {"POC_PROVISIONER_PASSWORD": pg._password, "POC_APP_PASSWORD": ledger._PASSWORD}
    with cluster.admin() as watcher:
        # посторонняя сессия в источнике задерживает CREATE DATABASE на сервере
        with cluster.admin(work.env.db):
            worker = subprocess.Popen([sys.executable, "worker.py", "take", work.env.db], cwd=ROOT, env=env)
            wait_copying(watcher, True)
            worker.send_signal(signal.SIGKILL)
            worker.wait(10)
            submit.cleanup(pg)
        wait_copying(watcher, False)
    assert leftovers() == before


def test_p2_2_foreign_grant_does_not_block_archive(pg, send, archive, reopen, work):
    other = pg.create_env()
    ledger.register(other)
    author = Work(other, ledger.new_attempt(other.db))
    run_sql(other, f"GRANT SELECT ON agro.field TO {work.env.role}")
    assert send(author) == "succeeded"
    run_sql(other, f"REVOKE SELECT ON agro.field FROM {work.env.role}")
    snap = archive(work)
    assert not db_exists(work.env.db)
    assert role_row(work.env.role)[0] is False
    run_sql(reopen(work, snap), "SELECT 1")


def lose_lock_once(pg, monkeypatch, name, then):
    done = []

    def lose(*args):
        if done:
            return
        done.append(None)
        drop_operation_lock()
        submit.recover(pg)
        done[0] = then()

    spy(monkeypatch, name, after=lose)
    return done


def test_p2_3_archive_without_claim_keeps_database(pg, archive, work, monkeypatch):
    make_log(work.env)
    done = lose_lock_once(pg, monkeypatch, "take", lambda: run_sql(work.env, "INSERT INTO agro.log VALUES (1)") or 1)
    with pytest.raises(submit.Conflict):
        archive(work)
    assert done == [1]
    assert log_count(work.env.db) == 1


def test_p2_3_late_reset_does_not_override_newer_one(pg, send, reset, work, monkeypatch):
    assert send(work) == "succeeded"
    submit.cleanup(pg)
    done = lose_lock_once(pg, monkeypatch, "restore", lambda: reset(work, 1))
    with pytest.raises((submit.Conflict, psycopg.Error)):
        reset(work, 1)
    assert ledger.environment(work.name) == (done[0].db, 2)
    run_sql(done[0], "SELECT 1")
    envs = {name for kind, name in leftovers() if kind == "db" and name.startswith("env_")}
    query = "SELECT db FROM environment"
    assert done[0].db in envs
    assert work.env.db not in envs
    assert done[0].db in {row[0] for row in ledger.rows(query)}


def test_p2_4_recover_fails_operation_without_deliveries_left(pg, work):
    op = submit.accept(pg, work.attempt, "k1")
    for _ in range(3):
        kill_worker(pg, "after_freeze", "run", op)
    with pytest.raises(psycopg.OperationalError):
        student(work.env).close()
    submit.recover(pg)
    assert_clean_failure(work)
    submit.accept(pg, work.attempt, "k2")


def test_p2_4_recover_fails_operation_killed_before_freeze(pg, work):
    op = submit.accept(pg, work.attempt, "k1")
    ledger.rows("UPDATE operation SET tries = 3 WHERE id = %s", op)
    submit.recover(pg)
    assert_clean_failure(work)


def test_p2_4_recover_leaves_running_delivery_alone(pg, deliver, work, monkeypatch):
    op = submit.accept(pg, work.attempt, "k1")
    ledger.rows("UPDATE operation SET tries = 2 WHERE id = %s", op)
    seen = []

    def maintain(*args):
        Background(lambda: submit.recover(pg)).wait(30)
        seen.append(True)

    spy(monkeypatch, "take", after=maintain)
    assert deliver(op) == "succeeded"
    assert seen
