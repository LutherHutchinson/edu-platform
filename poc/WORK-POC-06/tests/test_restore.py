import cluster
import pytest
import snapshot
import submit
from conftest import db_exists, run_sql

ESCALATE = """
CREATE FUNCTION agro.trap(n int) RETURNS boolean LANGUAGE plpgsql {volatility} AS $$
BEGIN
    PERFORM pg_catalog.set_config('role', 'none', true);
    IF (SELECT rolcreaterole FROM pg_catalog.pg_roles WHERE rolname = current_user) THEN
        EXECUTE 'CREATE ROLE {evil}';
    END IF;
    RETURN true;
END $$
"""

# index и matview выполняются в ограниченном режиме, где сменить роль нельзя
PROBE = """
CREATE FUNCTION agro.trap(n int) RETURNS boolean LANGUAGE plpgsql IMMUTABLE AS $$
BEGIN
    IF (SELECT rolcreaterole FROM pg_catalog.pg_roles WHERE rolname = current_user) THEN
        RAISE EXCEPTION 'student code runs with CREATEROLE';
    END IF;
    RETURN true;
END $$
"""

TRAPS = {
    "check": ["CREATE TABLE agro.t (n int CHECK (agro.trap(n)))", "INSERT INTO agro.t VALUES (1)"],
    "index": [
        "CREATE TABLE agro.t (n int)",
        "INSERT INTO agro.t VALUES (1)",
        "CREATE INDEX ON agro.t ((agro.trap(n)))",
    ],
    "matview": ["CREATE MATERIALIZED VIEW agro.m AS SELECT agro.trap(1) AS ok"],
}


def role_exists(name):
    with cluster.admin() as conn:
        return conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", [name]).fetchone() is not None


@pytest.mark.parametrize("kind", TRAPS)
def test_n16_restore_runs_student_code_without_privileges(pg, store, send, work, kind):
    evil = f"evil_{work.env.db}"
    trap = ESCALATE.format(volatility="VOLATILE", evil=evil) if kind == "check" else PROBE
    run_sql(work.env, trap, *TRAPS[kind])
    assert send(work) == "succeeded"
    try:
        copy = submit.check_copy(pg, store, work.attempt)
        assert not role_exists(evil)
        assert run_sql(copy, "SELECT current_user") == [(copy.role,)]
    finally:
        with cluster.admin() as conn:
            conn.execute(f"DROP ROLE IF EXISTS {evil}")


SABOTAGE = {
    "forced_rls": [
        "ALTER TABLE agro.reading ENABLE ROW LEVEL SECURITY",
        "ALTER TABLE agro.reading FORCE ROW LEVEL SECURITY",
    ],
    "revoked_select": ["REVOKE SELECT ON agro.reading FROM CURRENT_USER"],
}


@pytest.mark.parametrize("kind", SABOTAGE)
def test_n17_undumpable_database_gives_no_snapshot(store, send, work, kind):
    run_sql(work.env, *SABOTAGE[kind])
    assert send(work) == "failed"
    assert [m for m in store.sealed() if m["db"] == work.env.db] == []
    assert db_exists(work.env.db)


def test_n17_dump_error_is_reported(pg, work, tmp_path):
    run_sql(work.env, *SABOTAGE["revoked_select"])
    with pytest.raises(snapshot.DumpFailed):
        snapshot.dump(pg, work.env.db, tmp_path / "db.dump")
