import contextlib
import os

import psycopg
import pytest
import snapshot
import submit
from conftest import db_exists, fingerprint, log_count, make_log, run_sql, spy


def test_b18_ac_006_14_archived_state_is_restored(pg, store, work):
    run_sql(work.env, "CREATE TABLE agro.step (n int)", "INSERT INTO agro.step VALUES (7)")
    before = fingerprint(work.env.db)
    manifest = submit.archive(pg, store, work.name)
    assert not db_exists(work.env.db)
    assert store.read(manifest)["status"] == "sealed"
    env = submit.reopen(pg, store, work.name, manifest)
    assert env.generation == 2
    assert fingerprint(env.db) == before


def test_b18_acl_of_dropped_role_does_not_block_reopen(pg, store, work):
    run_sql(
        work.env,
        "GRANT SELECT ON agro.field TO PUBLIC",
        "REVOKE INSERT ON agro.sensor FROM CURRENT_USER",
        "ALTER DEFAULT PRIVILEGES IN SCHEMA agro GRANT SELECT ON TABLES TO PUBLIC",
    )
    manifest = submit.archive(pg, store, work.name)
    env = submit.reopen(pg, store, work.name, manifest)
    assert run_sql(env, "SELECT count(*) FROM agro.field") == [(20,)]


def test_b18_write_during_archive_is_not_lost(pg, store, work, monkeypatch):
    make_log(work.env)
    accepted = []

    def write(*args):
        with contextlib.suppress(psycopg.Error):
            run_sql(work.env, "INSERT INTO agro.log VALUES (1)")
            accepted.append(1)

    dumped = spy(monkeypatch, "dump", after=write)
    manifest = submit.archive(pg, store, work.name)
    assert dumped
    assert log_count(submit.reopen(pg, store, work.name, manifest).db) == len(accepted)


def assert_database_kept(pg, store, work):
    with pytest.raises(snapshot.SnapshotError):
        submit.archive(pg, store, work.name)
    assert db_exists(work.env.db)
    assert run_sql(work.env, "SELECT 1") == [(1,)]


def test_b18_ac_006_15_failed_snapshot_keeps_database(pg, store, work):
    run_sql(work.env, "REVOKE SELECT ON agro.reading FROM CURRENT_USER")
    assert_database_kept(pg, store, work)


def test_b18_truncated_dump_keeps_database(pg, store, work, monkeypatch):
    spy(monkeypatch, "dump", after=lambda pg, db, path: os.truncate(path, path.stat().st_size // 2))
    assert_database_kept(pg, store, work)
