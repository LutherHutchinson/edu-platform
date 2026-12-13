"""Сбой сервера отличается от ошибки запроса на настоящем учебном кластере (AC-010-09)."""

import pytest
from runner_support import close_session, in_session, open_session, run

# настоящий 53200 от сервера: таблица блокировок кластера заканчивается
EXHAUST = """
CREATE FUNCTION exhaust() RETURNS void LANGUAGE plpgsql AS $$
BEGIN FOR i IN 1..10000000 LOOP PERFORM pg_advisory_xact_lock(i); END LOOP; END $$
"""


def raising(code):
    return f"""
    CREATE FUNCTION fail() RETURNS int LANGUAGE plpgsql AS $$ BEGIN RAISE SQLSTATE '{code}'; END $$;
    CREATE VIEW v AS SELECT fail();
    """


def test_exhausted_server_memory_is_an_infrastructure_error(serve, env):
    url = serve()
    run(url, env, EXHAUST)

    _, (_, data) = run(url, env, "SELECT exhaust()")
    _, (_, after) = run(url, env, "SELECT 1")

    assert (data["status"], data["error"]["code"]) == ("infra_error", "53200")
    assert after["status"] == "succeeded"


def test_server_fault_keeps_the_session(serve, env):
    url = serve()
    run(url, env, EXHAUST)
    sid, _ = open_session(url, env)
    in_session(url, env, sid, "BEGIN")

    _, (_, data) = in_session(url, env, sid, "SELECT exhaust()")
    _, (_, rollback) = in_session(url, env, sid, "ROLLBACK")

    assert data["status"] == "infra_error"
    assert rollback["status"] == "succeeded"
    close_session(url, env, sid)


# коды выбирает автор функции: студент не должен так превращать провал проверки в сбой
@pytest.mark.parametrize("code", ["53100", "53200", "58030", "XX001", "08006", "57P01"])
def test_raised_code_stays_a_query_error(serve, env, code):
    url = serve()
    run(url, env, raising(code))

    _, (_, data) = run(url, env, "SELECT * FROM v")

    assert (data["status"], data["error"]["code"]) == ("sql_error", code)


def test_raise_with_errcode_option_stays_a_query_error(serve, env):
    url = serve()
    fail = "CREATE FUNCTION fail() RETURNS void LANGUAGE plpgsql AS $$ BEGIN RAISE 'x' USING ERRCODE = '53100'; END $$"
    run(url, env, fail)

    _, (_, data) = run(url, env, "SELECT fail()")

    assert (data["status"], data["error"]["code"]) == ("sql_error", "53100")
