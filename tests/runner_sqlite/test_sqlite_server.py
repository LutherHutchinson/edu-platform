"""WORK-M1B-002, срез 2: SQLite-runner по HTTP, критерии R5-R11"""

import os
import threading
import time
from uuid import uuid4

import pytest
from sqlite_server_support import DB, VERSION, call, cap, execute, service  # noqa: F401

ENDLESS = "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM c) SELECT count(*) FROM c"


def test_a_select_returns_the_postgres_shaped_result(service):  # noqa: F811
    service.database()

    _, (status, reply) = execute(service, "SELECT a, b FROM t ORDER BY a")

    assert status == 200 and reply["status"] == "succeeded", reply
    assert [c["name"] for c in reply["columns"]] == ["a", "b"]
    assert reply["rows"] == [[1, "x"], [2, None]]
    assert (reply["row_count"], reply["truncated"]) == (2, False)


def test_a_command_without_rows_has_no_columns(service):  # noqa: F811
    service.database()

    _, (_, reply) = execute(service, "INSERT INTO t VALUES (3, 'y')")

    assert reply["status"] == "succeeded" and reply["columns"] == [] and reply["rows"] == []


@pytest.mark.parametrize("engine", ["postgresql", "SQLite", " sqlite", "sqlite3", "", None, 1])
def test_a_foreign_engine_is_refused_before_the_registry(service, engine):  # noqa: F811
    service.database()
    eid = str(uuid4())

    status, reply = call(service.url, "POST", "/v1/executions", cap(eid), _body(eid, engine=engine))

    assert status in (400, 409), reply
    assert service.registry.find(eid) is None


@pytest.mark.parametrize("version", ["3.0.0", "18", "", VERSION + ".1", " " + VERSION])
def test_a_foreign_version_is_refused_before_the_registry(service, version):  # noqa: F811
    service.database()
    eid = str(uuid4())

    status, reply = call(service.url, "POST", "/v1/executions", cap(eid), _body(eid, engine_version=version))

    assert (status, reply) == (409, {"error": "engine_mismatch"})
    assert service.registry.find(eid) is None


def test_a_postgres_request_gets_engine_mismatch(service):  # noqa: F811
    eid = str(uuid4())

    status, reply = call(
        service.url, "POST", "/v1/executions", cap(eid), _body(eid, engine="postgresql", engine_version="18")
    )

    assert (status, reply) == (409, {"error": "engine_mismatch"})


def test_the_session_mode_is_unsupported(service):  # noqa: F811
    service.database()
    eid, sid = str(uuid4()), str(uuid4())

    status, reply = call(service.url, "POST", "/v1/executions", cap(eid), _body(eid, mode="session", session_id=sid))

    assert (status, reply) == (409, {"error": "session_unsupported"})
    assert service.registry.find(eid) is None


def test_the_session_routes_do_not_exist(service):  # noqa: F811
    sid = str(uuid4())
    token = cap(sid)
    data = {"session_id": sid, "db_name": DB, "generation": 1}

    assert call(service.url, "POST", "/v1/sessions", token, data)[0] == 404
    assert call(service.url, "DELETE", f"/v1/sessions/{sid}", token)[0] == 404


def test_an_sql_error_is_the_students(service):  # noqa: F811
    service.database()

    _, (_, reply) = execute(service, "SELECT * FROM missing")

    assert reply["status"] == "sql_error" and "missing" in reply["error"]["message"]


def test_a_denied_statement_is_an_sql_error_not_a_failure(service):  # noqa: F811
    service.database()

    _, (_, reply) = execute(service, "ATTACH DATABASE '/etc/passwd' AS x")

    assert reply["status"] == "sql_error", reply


def test_a_row_limit_cuts_the_result_and_marks_it(service):  # noqa: F811
    service.database(script="CREATE TABLE t (a); " + "".join(f"INSERT INTO t VALUES ({i});" for i in range(30)))

    _, (_, reply) = execute(service, "SELECT a FROM t", limits={"timeout_ms": 1000, "max_rows": 5, "max_bytes": 10_000})

    assert len(reply["rows"]) == 5 and reply["truncated"] is True


def test_the_limits_are_clamped_by_the_runner_ceilings(service):  # noqa: F811
    service.database()
    start = time.monotonic()

    _, (_, reply) = execute(service, ENDLESS, limits={"timeout_ms": 60_000, "max_rows": 10, "max_bytes": 10_000})

    assert reply["status"] == "cancelled" and reply["error"]["code"] == "timeout"
    assert time.monotonic() - start < 10


def test_a_timeout_is_the_students_cancelled_with_a_code(service):  # noqa: F811
    service.database()

    _, (_, reply) = execute(service, ENDLESS, limits={"timeout_ms": 500, "max_rows": 10, "max_bytes": 10_000})

    assert reply["status"] == "cancelled" and reply["error"]["code"] == "timeout"


def test_a_limit_status_is_an_sql_error_with_the_code_limit(service):  # noqa: F811
    service.database()

    _, (_, reply) = execute(service, "SELECT zeroblob(2000000000)")

    assert reply["status"] == "sql_error" and reply["error"]["code"] == "limit", reply


def test_a_missing_database_file_is_a_failure_and_creates_nothing(service):  # noqa: F811
    _, (_, reply) = execute(service, "SELECT 1")

    assert reply["status"] == "infra_error" and reply["error"]["code"] == "bad_database_path"
    assert os.listdir(service.root) == []


@pytest.mark.parametrize("db", ["../etc", "env_0123456789abcde/../x", "env_0123456789ABCDEF", "x" * 20, "/etc/passwd"])
def test_a_db_name_that_is_not_a_name_is_refused(service, db):  # noqa: F811
    eid = str(uuid4())

    status, _ = call(service.url, "POST", "/v1/executions", cap(eid, db=db), _body(eid, db_name=db))

    assert status == 400 and service.registry.find(eid) is None


def test_a_symlink_as_the_database_file_is_refused(service, tmp_path):  # noqa: F811
    outside = tmp_path / "outside.db"
    import sqlite3

    sqlite3.connect(outside).close()
    folder = os.path.join(service.root, DB)
    os.makedirs(folder)
    os.symlink(outside, os.path.join(folder, "g1.db"))

    _, (_, reply) = execute(service, "CREATE TABLE leak (x)")

    assert reply["status"] == "infra_error" and reply["error"]["code"] == "bad_database_path"


def test_a_replay_returns_the_same_result_and_does_not_run_twice(service):  # noqa: F811
    service.database()
    eid, (_, first) = execute(service, "INSERT INTO t VALUES (9, 'z')")

    _, (status, second) = execute(service, "INSERT INTO t VALUES (9, 'z')", eid=eid)
    _, (_, count) = execute(service, "SELECT count(*) FROM t WHERE a = 9")

    assert (first["status"], second["status"]) == ("succeeded", "succeeded")
    assert count["rows"] == [[1]]


def test_a_stale_generation_is_refused(service):  # noqa: F811
    service.database(generation=2)
    execute(service, "SELECT 1", generation=2)

    _, (status, reply) = execute(service, "SELECT 1", generation=1)

    assert (status, reply) == (409, {"error": "stale_generation"})


def test_a_capability_for_another_database_is_refused(service):  # noqa: F811
    eid = str(uuid4())

    status, reply = call(service.url, "POST", "/v1/executions", cap(eid, db="env_ffffffffffffffff"), _body(eid))

    assert (status, reply) == (403, {"error": "capability_mismatch"})


def test_a_running_query_is_cancelled(service):  # noqa: F811
    service.database()
    eid = str(uuid4())
    token = cap(eid)
    seen = {}

    def go():
        seen["reply"] = call(
            service.url,
            "POST",
            "/v1/executions",
            token,
            _body(eid, sql=ENDLESS, wait_ms=0, limits={"timeout_ms": 2000, "max_rows": 1, "max_bytes": 1000}),
        )

    thread = threading.Thread(target=go)
    thread.start()
    thread.join()
    time.sleep(0.5)
    status, reply = call(service.url, "POST", f"/v1/executions/{eid}/cancel", token)

    assert status == 200 and reply["status"] == "cancelled" and reply["error"]["code"] == "cancelled", reply


def test_a_failure_after_the_start_is_unknown_not_an_error(service, monkeypatch):  # noqa: F811
    from edu_runner.sqlite import executor

    service.database()
    monkeypatch.setattr(executor, "run_job", lambda *a, **k: {"status": "infra_error", "reason": "signal_SIGKILL"})

    _, (_, reply) = execute(service, "UPDATE t SET a = 5")

    assert reply["status"] == "unknown", reply


def test_a_failure_before_the_start_is_an_infra_error(service, monkeypatch):  # noqa: F811
    from edu_runner.sqlite import executor

    service.database()
    monkeypatch.setattr(executor, "run_job", lambda *a, **k: {"status": "infra_error", "reason": "worker_not_ready"})

    _, (_, reply) = execute(service, "SELECT 1")

    assert reply["status"] == "infra_error" and reply["error"]["code"] == "worker_not_ready"


def _body(eid, **over):
    from sqlite_server_support import body

    return body(eid, **over)
