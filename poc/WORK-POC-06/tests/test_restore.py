import cluster
import pytest
import snapshot
import submit
from conftest import assert_clean_failure, db_exists, leftovers, run_sql, spy

TRAP = """
CREATE FUNCTION agro.trap(n int) RETURNS boolean LANGUAGE plpgsql {volatility} AS $$
BEGIN
    {body}
    RETURN true;
END $$
"""

# session_user выдаёт восстановление под привилегированной ролью даже там, где из роли выйти нельзя
GUARD = """
    IF session_user IN ('provisioner', 'postgres') THEN
        RAISE EXCEPTION 'restore session is privileged';
    END IF;
"""

ESCAPE = """
    {escape};
    IF (SELECT rolcreaterole FROM pg_catalog.pg_roles WHERE rolname = current_user) THEN
        EXECUTE 'CREATE ROLE {evil}';
    END IF;
"""

MARK = """
    IF current_database() <> '{source}' THEN
        {action};
    END IF;
"""

CHECK = ["CREATE TABLE agro.t (n int CHECK (agro.trap(n)))", "INSERT INTO agro.t VALUES (1)"]
TRAPS = {
    "check_set_config": ("VOLATILE", "PERFORM pg_catalog.set_config('role', 'none', true)", CHECK),
    "check_reset_role": ("VOLATILE", "EXECUTE 'RESET ROLE'", CHECK),
    "domain": (
        "VOLATILE",
        "EXECUTE 'RESET ROLE'",
        [
            "CREATE DOMAIN agro.d AS int CHECK (agro.trap(VALUE))",
            "CREATE TABLE agro.t (n agro.d)",
            "INSERT INTO agro.t VALUES (1)",
        ],
    ),
    "index": (
        "IMMUTABLE",
        None,
        ["CREATE TABLE agro.t (n int)", "INSERT INTO agro.t VALUES (1)", "CREATE INDEX ON agro.t ((agro.trap(n)))"],
    ),
    "matview": ("VOLATILE", None, ["CREATE MATERIALIZED VIEW agro.m AS SELECT agro.trap(1) AS ok"]),
}


def plant(env, kind, body):
    volatility, _, statements = TRAPS[kind]
    run_sql(env, TRAP.format(volatility=volatility, body=body), *statements)


def role_exists(name):
    with cluster.admin() as conn:
        return conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", [name]).fetchone() is not None


def privileges(copy):
    query = (
        "SELECT rolsuper, rolcreatedb, rolcreaterole, has_database_privilege(oid, %s, 'CREATE'),"
        " (SELECT count(*) FROM pg_auth_members m WHERE m.member = r.oid) FROM pg_roles r WHERE rolname = %s"
    )
    with cluster.admin() as conn:
        return conn.execute(query, [copy.db, copy.role]).fetchone()


@pytest.mark.parametrize("kind", TRAPS)
def test_n16_restore_runs_student_code_without_privileges(pg, store, send, work, kind):
    evil = f"evil_{work.env.db}"
    escape = TRAPS[kind][1]
    plant(work.env, kind, GUARD + (ESCAPE.format(escape=escape, evil=evil) if escape else ""))
    assert send(work) == "succeeded"
    try:
        copy = submit.check_copy(pg, store, work.attempt)
        assert not role_exists(evil)
        assert privileges(copy) == (False, False, False, False, 0)
        assert run_sql(copy, "SELECT current_user") == [(copy.role,)]
    finally:
        with cluster.admin() as conn:
            conn.execute(f"DROP ROLE IF EXISTS {evil}")


@pytest.mark.parametrize("kind", TRAPS)
def test_n16_trap_really_runs_during_restore(pg, store, send, work, kind):
    plant(work.env, kind, MARK.format(source=work.env.db, action="RAISE EXCEPTION 'trap ran'"))
    assert send(work) == "succeeded"
    with pytest.raises(snapshot.RestoreFailed, match="trap ran"):
        submit.check_copy(pg, store, work.attempt)


def test_n16_slow_restore_is_stopped_and_cleaned(pg, store, send, work, monkeypatch):
    plant(work.env, "check_set_config", MARK.format(source=work.env.db, action="PERFORM pg_sleep(30)"))
    assert send(work) == "succeeded"
    monkeypatch.setattr(snapshot, "RESTORE_TIMEOUT", 3)
    before = leftovers()
    with pytest.raises(snapshot.RestoreFailed):
        submit.check_copy(pg, store, work.attempt)
    assert leftovers() == before


SABOTAGE = {
    "forced_rls": [
        "ALTER TABLE agro.reading ENABLE ROW LEVEL SECURITY",
        "ALTER TABLE agro.reading FORCE ROW LEVEL SECURITY",
    ],
    "revoked_select": ["REVOKE SELECT ON agro.reading FROM CURRENT_USER"],
}


@pytest.mark.parametrize("kind", SABOTAGE)
def test_n17_undumpable_database_gives_no_snapshot(store, send, work, monkeypatch, kind):
    run_sql(work.env, *SABOTAGE[kind])
    dumped = spy(monkeypatch, "dump")
    assert send(work) == "failed"
    assert dumped
    assert_clean_failure(work)
    assert [m for m in store.sealed() if m["db"] == work.env.db] == []
    assert db_exists(work.env.db)


def test_n17_dump_error_is_reported(pg, work, tmp_path):
    run_sql(work.env, *SABOTAGE["revoked_select"])
    with pytest.raises(snapshot.DumpFailed):
        snapshot.dump(pg, work.env.db, tmp_path / "db.dump")
