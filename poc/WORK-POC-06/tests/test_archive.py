import contextlib

import psycopg
import pytest
import snapshot
import submit
from conftest import db_exists, fingerprint, leftovers, log_count, make_log, run_sql, spy


def test_b18_ac_006_14_archived_state_is_restored(pg, work):
    run_sql(work.env, "CREATE TABLE agro.step (n int)", "INSERT INTO agro.step VALUES (7)")
    before = fingerprint(work.env.db)
    snap = submit.archive(pg, work.name)
    assert not db_exists(work.env.db)
    env = submit.reopen(pg, work.name, snap)
    assert env.generation == 2
    assert fingerprint(env.db) == before


def test_b18_acl_of_dropped_role_does_not_block_reopen(pg, work):
    run_sql(
        work.env,
        "GRANT SELECT ON agro.field TO PUBLIC",
        "REVOKE INSERT ON agro.sensor FROM CURRENT_USER",
        "ALTER DEFAULT PRIVILEGES IN SCHEMA agro GRANT SELECT ON TABLES TO PUBLIC",
    )
    snap = submit.archive(pg, work.name)
    env = submit.reopen(pg, work.name, snap)
    assert run_sql(env, "SELECT count(*) FROM agro.field") == [(20,)]


def test_b18_write_during_archive_is_not_lost(pg, work, monkeypatch):
    make_log(work.env)
    accepted = []

    def write(*args):
        with contextlib.suppress(psycopg.Error):
            run_sql(work.env, "INSERT INTO agro.log VALUES (1)")
            accepted.append(1)

    copied = spy(monkeypatch, "take", after=write)
    snap = submit.archive(pg, work.name)
    assert copied
    assert log_count(submit.reopen(pg, work.name, snap).db) == len(accepted)


@pytest.mark.parametrize("limit, value", [("COPY_TIMEOUT", 0.001), ("MAX_SIZE", 1024)])
def test_b18_ac_006_15_failed_snapshot_keeps_database(pg, work, monkeypatch, limit, value):
    submit.cleanup(pg)
    before = leftovers()
    monkeypatch.setattr(snapshot, limit, value)
    with pytest.raises(snapshot.CopyFailed):
        submit.archive(pg, work.name)
    assert db_exists(work.env.db)
    assert run_sql(work.env, "SELECT 1") == [(1,)]
    assert leftovers() == before
