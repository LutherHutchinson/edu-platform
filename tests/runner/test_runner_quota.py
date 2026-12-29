"""Квота объёма учебной базы (WORK-M1A-028)."""

import pytest
from runner_support import LIMITS, close_session, in_session, open_session, rows_of, run

# пустая база PostgreSQL занимает около 8 МБ, поэтому 1 МБ всегда превышен
OVER = {**LIMITS, "max_db_bytes": 1_000_000}
WITHIN = {**LIMITS, "max_db_bytes": 100_000_000}
GROW = "CREATE TABLE bulk AS SELECT repeat('x', 1000) AS pad FROM generate_series(1, 4000)"


def result(res):
    return res[1][1]


def assert_refused(data):
    assert data["status"] == "sql_error"
    assert data["error"]["code"] == "quota_exceeded"
    assert "МБ" in data["error"]["message"]


def test_a_database_over_quota_takes_no_sql_and_others_keep_working(serve, make_env, prov):
    url = serve()
    full, other = make_env(), make_env()
    rows_of(prov, full, "INSERT INTO sink VALUES (1) RETURNING id")

    refused = result(run(url, full, "INSERT INTO sink VALUES (2)", limits=OVER))
    works = result(run(url, other, "SELECT 1", limits=WITHIN))

    assert_refused(refused)
    assert works["status"] == "succeeded"
    assert rows_of(prov, full, "SELECT id FROM sink") == [(1,)]


# DROP не запускает код студента, поэтому вырасти от него база не может
@pytest.mark.parametrize("sql", ["DROP TABLE sink", "  drop table IF EXISTS sink CASCADE ;\n"])
def test_a_single_drop_table_works_over_quota(serve, env, prov, sql):
    data = result(run(serve(), env, sql, limits=OVER))

    assert data["status"] == "succeeded"
    assert rows_of(prov, env, "SELECT to_regclass('sink') IS NULL") == [(True,)]


@pytest.mark.parametrize(
    "sql",
    [
        "DROP TABLE nothing; INSERT INTO sink VALUES (1)",
        "DROP TABLE IF EXISTS nothing;;INSERT INTO sink VALUES (1);",
        "ROLLBACK; INSERT INTO sink VALUES (1)",
        "DROP TABLESPACE nothing",
        "DROP FUNCTION nothing",
        "INSERT INTO sink VALUES (1) -- DROP TABLE sink",
        "-- x\nDROP TABLE IF EXISTS nothing\n; INSERT INTO sink VALUES (1)",
        "DELETE FROM sink",
        'DROP TABLE IF EXISTS "a;b"',
        "VACUUM FULL sink",
    ],
)
def test_nothing_else_works_over_quota(serve, env, prov, sql):
    assert_refused(result(run(serve(), env, sql, limits=OVER)))
    assert rows_of(prov, env, "SELECT count(*) FROM sink") == [(0,)]


def test_truncate_is_refused_because_its_trigger_can_grow_the_database(serve, env, prov):
    url = serve()
    grow = "BEGIN INSERT INTO bulk SELECT repeat('x', 1000) FROM generate_series(1, 4000); RETURN NULL; END"
    setup = [
        "CREATE TABLE bulk (pad text)",
        f"CREATE FUNCTION grow() RETURNS trigger LANGUAGE plpgsql AS $$ {grow} $$",
        "CREATE TRIGGER grow BEFORE TRUNCATE ON sink EXECUTE FUNCTION grow()",
    ]
    for sql in setup:
        assert result(run(url, env, sql))["status"] == "succeeded"

    assert_refused(result(run(url, env, "TRUNCATE sink", limits=OVER)))
    assert rows_of(prov, env, "SELECT count(*) FROM bulk") == [(0,)]


def test_a_full_transaction_is_left_by_rollback_and_only_then_a_table_is_dropped(serve, env, prov):
    url = serve()
    sid, _ = open_session(url, env)
    in_session(url, env, sid, "BEGIN", limits=WITHIN)

    dropped = result(in_session(url, env, sid, "DROP TABLE sink", limits=OVER))
    committed = result(in_session(url, env, sid, "COMMIT", limits=OVER))
    left = result(in_session(url, env, sid, "ROLLBACK", limits=OVER))
    after = result(in_session(url, env, sid, "DROP TABLE sink", limits=OVER))

    assert_refused(dropped)
    assert_refused(committed)
    assert left["status"] == after["status"] == "succeeded"
    assert rows_of(prov, env, "SELECT to_regclass('sink') IS NULL") == [(True,)]


@pytest.mark.parametrize("leave", ["ROLLBACK AND CHAIN", "ROLLBACK TO SAVEPOINT s"])
def test_a_table_is_not_dropped_while_the_transaction_goes_on(serve, env, leave):
    url = serve()
    sid, _ = open_session(url, env)
    in_session(url, env, sid, "BEGIN; SAVEPOINT s; SELECT 1/0", limits=WITHIN)

    broken = result(in_session(url, env, sid, "DROP TABLE sink", limits=OVER))
    left = result(in_session(url, env, sid, leave, limits=OVER))
    dropped = result(in_session(url, env, sid, "DROP TABLE sink", limits=OVER))

    assert left["status"] == "succeeded"
    assert_refused(broken)
    assert_refused(dropped)


def test_after_the_drop_the_same_quota_lets_queries_run(serve, env, prov):
    url = serve()
    size = rows_of(prov, env, "SELECT pg_database_size(current_database())")[0][0]
    limits = {**LIMITS, "max_db_bytes": size + 2_000_000}
    run(url, env, GROW, limits=limits)

    refused = result(run(url, env, "SELECT 1", limits=limits))
    result(run(url, env, "DROP TABLE bulk", limits=limits))

    assert_refused(refused)
    assert result(run(url, env, "SELECT 1", limits=limits))["status"] == "succeeded"


def test_the_refusal_names_the_way_out(serve, env):
    message = result(run(serve(), env, "SELECT 1", limits=OVER))["error"]["message"]

    assert "DROP TABLE" in message and "ROLLBACK" in message


@pytest.mark.parametrize("limits", [WITHIN, LIMITS])
def test_within_quota_or_without_one_the_query_runs(serve, env, limits):
    assert result(run(serve(), env, "SELECT 1", limits=limits))["status"] == "succeeded"


def test_growth_inside_a_session_stops_the_next_command(serve, env, prov):
    url = serve()
    size = rows_of(prov, env, "SELECT pg_database_size(current_database())")[0][0]
    limits = {**LIMITS, "max_db_bytes": size + 2_000_000}
    sid, _ = open_session(url, env)
    in_session(url, env, sid, "BEGIN", limits=limits)
    grown = result(in_session(url, env, sid, GROW, limits=limits))
    in_session(url, env, sid, "SELECT 1/0", limits=limits)

    refused = result(in_session(url, env, sid, "ROLLBACK; INSERT INTO sink VALUES (1)", limits=limits))

    assert grown["status"] == "succeeded"
    assert_refused(refused)
    assert close_session(url, env, sid)[0] == 200
    assert rows_of(prov, env, "SELECT count(*) FROM sink") == [(0,)]


def test_the_check_does_not_start_the_transaction_of_a_session(serve, env):
    url = serve()
    sid, _ = open_session(url, env)
    in_session(url, env, sid, "BEGIN", limits=WITHIN)

    data = result(in_session(url, env, sid, "SET TRANSACTION ISOLATION LEVEL SERIALIZABLE", limits=WITHIN))

    assert data["status"] == "succeeded"


def test_own_functions_and_search_path_do_not_hide_the_size(serve, env, prov):
    url = serve()
    fake = "CREATE FUNCTION public.pg_database_size(name) RETURNS bigint LANGUAGE sql AS 'SELECT 0::bigint'"
    rows_of(prov, env, f"SELECT 1; {fake}")
    rows_of(prov, env, "SELECT 1; ALTER ROLE CURRENT_USER SET search_path = public, pg_catalog")

    assert_refused(result(run(url, env, "SELECT 1", limits=OVER)))


@pytest.mark.parametrize("bad", [0, -1, "100", True])
def test_a_bad_quota_is_refused(serve, env, bad):
    _, res = run(serve(), env, "SELECT 1", limits={**LIMITS, "max_db_bytes": bad})

    assert res[0] == 400
