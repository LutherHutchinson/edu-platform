import pytest
import snapshot
import submit
from conftest import db_exists, fingerprint, run_sql


def test_b18_ac_006_14_archived_state_is_restored(pg, store, work):
    run_sql(work.env, "CREATE TABLE agro.step (n int)", "INSERT INTO agro.step VALUES (7)")
    before = fingerprint(work.env.db)
    manifest = submit.archive(pg, store, work.name)
    assert not db_exists(work.env.db)
    assert store.read(manifest)["status"] == "sealed"
    env = submit.reopen(pg, store, work.name, manifest)
    assert env.generation == 2
    assert fingerprint(env.db) == before


def test_b18_ac_006_15_failed_snapshot_keeps_database(pg, store, work):
    run_sql(work.env, "REVOKE SELECT ON agro.reading FROM CURRENT_USER")
    with pytest.raises(snapshot.SnapshotError):
        submit.archive(pg, store, work.name)
    assert db_exists(work.env.db)
