"""WORK-M1B-002, срез 3b: клиент административного API, критерии P1-P5"""

import socket

import pytest
from sqlite_server_support import DB, KEY, execute, service  # noqa: F401

from modules.environments.sqlite_provisioner import (
    SqliteCluster,
    SqliteError,
    SqliteFreezeFailed,
    SqliteScriptError,
    SqliteTooLarge,
    SqliteUnavailable,
)

SNAP = "snap_0123456789abcdef"
SCRIPT = "CREATE TABLE t (a, b); INSERT INTO t VALUES (1, 'x'), (2, NULL)"
QUOTA = 1024 * 1024


def cluster(svc, generation=1, quota=QUOTA, key=KEY):
    return SqliteCluster(svc.url, key, generation, quota)


def test_create_makes_a_database_that_serves_queries(service):  # noqa: F811
    c = cluster(service)

    c.create(DB, SCRIPT)

    assert c.ready(DB) and c.exists(DB) and c.size(DB) > 0
    assert execute(service, "SELECT count(*) FROM t")[1][1]["rows"] == [[2]]


def test_create_is_idempotent(service):  # noqa: F811
    c = cluster(service)
    c.create(DB, SCRIPT)

    c.create(DB, SCRIPT)

    assert c.ready(DB)


def test_a_missing_database_is_not_ready(service):  # noqa: F811
    c = cluster(service)

    assert not c.ready(DB) and not c.exists(DB)


def test_catalog_lists_tables_and_columns(service):  # noqa: F811
    c = cluster(service)
    c.create(DB, SCRIPT)

    assert c.catalog(DB) == {"t": ["a", "b"]}


def test_drop_removes_the_database_and_repeats_safely(service):  # noqa: F811
    c = cluster(service)
    c.create(DB, SCRIPT)

    c.drop(DB)
    c.drop(DB)

    assert not c.ready(DB)


def test_generations_are_separate_files(service):  # noqa: F811
    first, second = cluster(service, 1), cluster(service, 2)
    first.create(DB, SCRIPT)

    assert not second.ready(DB)


def test_a_failing_script_is_a_script_error_with_a_text(service):  # noqa: F811
    c = cluster(service)

    with pytest.raises(SqliteScriptError) as err:
        c.create(DB, "INSERT INTO nope VALUES (1)")

    assert err.value.message and not c.ready(DB)


def test_the_quota_is_passed_to_the_runner(service):  # noqa: F811
    c = cluster(service, quota=64 * 1024)
    fill = "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM c WHERE x < 5000) SELECT randomblob(900) FROM c"

    with pytest.raises(SqliteScriptError):
        c.create(DB, f"CREATE TABLE t (a); INSERT INTO t {fill}")


def test_size_of_a_missing_database_is_an_error(service):  # noqa: F811
    with pytest.raises(SqliteError):
        cluster(service).size(DB)


def test_a_wrong_key_is_unavailable_not_a_script_error(service):  # noqa: F811
    c = cluster(service, key=b"x" * 32)

    with pytest.raises(SqliteUnavailable):
        c.create(DB, SCRIPT)


def test_a_dead_runner_is_unavailable():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    c = SqliteCluster(f"http://127.0.0.1:{port}", KEY, 1, QUOTA)

    with pytest.raises(SqliteUnavailable):
        c.create(DB, SCRIPT)
    with pytest.raises(SqliteUnavailable):
        c.ready(DB)


def test_an_https_url_is_refused():
    with pytest.raises(ValueError):
        SqliteCluster("https://runner:1", KEY, 1, QUOTA)


def test_snapshot_cycle_through_the_client(service):  # noqa: F811
    c = cluster(service)
    c.create(DB, SCRIPT)

    c.freeze(DB)
    size = c.take(DB, SNAP)
    c.unfreeze(DB)

    assert size > 0 and c.snapshot_leftovers() == {SNAP}
    other = cluster(service, 2)
    other.restore(SNAP, "env_fedcba9876543210")
    assert execute(service, "SELECT count(*) FROM t", db="env_fedcba9876543210", generation=2)[1][1]["rows"] == [[2]]
    c.drop(SNAP)
    assert c.snapshot_leftovers() == set()


def test_a_frozen_database_blocks_queries_until_unfrozen(service):  # noqa: F811
    c = cluster(service)
    c.create(DB, SCRIPT)

    c.freeze(DB)
    assert execute(service, "SELECT 1")[1][0] == 409
    c.unfreeze(DB)

    assert execute(service, "SELECT 1")[1][1]["status"] == "succeeded"


def test_take_without_a_freeze_is_refused(service):  # noqa: F811
    c = cluster(service)
    c.create(DB, SCRIPT)

    with pytest.raises(SqliteError):
        c.take(DB, SNAP)


def test_a_busy_database_is_a_freeze_failure(service):  # noqa: F811
    c = cluster(service)
    c.create(DB, SCRIPT)
    service.executor.freeze_wait = 0.1
    endless = "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM c) SELECT count(*) FROM c"
    from uuid import uuid4  # noqa: PLC0415

    from sqlite_server_support import body, call, cap  # noqa: PLC0415

    eid = str(uuid4())
    limits = {"timeout_ms": 2000, "max_rows": 1, "max_bytes": 1000}
    call(service.url, "POST", "/v1/executions", cap(eid), body(eid, sql=endless, wait_ms=0, limits=limits))
    import time  # noqa: PLC0415

    # ждём, пока запрос реально займёт базу, а не фиксированную паузу
    end = time.monotonic() + 5
    while not service.executor._runs and time.monotonic() < end:
        time.sleep(0.02)

    with pytest.raises(SqliteFreezeFailed):
        c.freeze(DB)


def test_a_too_large_snapshot_is_refused(service):  # noqa: F811
    c = cluster(service)
    c.create(DB, SCRIPT)
    c.freeze(DB)

    with pytest.raises(SqliteTooLarge):
        SqliteCluster(service.url, KEY, 1, 1024).take(DB, SNAP)


def test_restore_without_a_snapshot_is_an_error(service):  # noqa: F811
    with pytest.raises(SqliteError):
        cluster(service).restore(SNAP, DB)


def test_driver_hooks_that_postgres_needs_are_neutral(service):  # noqa: F811
    c = cluster(service)

    assert c.open_transaction(DB) is False
    assert c.has_source_access(DB) is True
    assert c.terminate(DB) is None


def test_a_long_script_with_astral_characters_fits_the_request(service):  # noqa: F811
    c = cluster(service)
    script = "CREATE TABLE t (a); -- " + "\U0001f600" * 90_000

    c.create(DB, script)

    assert c.ready(DB)


@pytest.mark.parametrize("op", ["ready", "size", "catalog", "leftovers"])
def test_a_reply_without_the_expected_field_is_unavailable(op, monkeypatch, service):  # noqa: F811
    c = cluster(service)
    monkeypatch.setattr(c, "_post", lambda body, token, timeout=None: (200, {}))
    call = {
        "ready": lambda: c.ready(DB),
        "size": lambda: c.size(DB),
        "catalog": lambda: c.catalog(DB),
        "leftovers": c.snapshot_leftovers,
    }[op]

    with pytest.raises(SqliteUnavailable):
        call()


def test_a_garbage_error_code_is_unavailable(monkeypatch, service):  # noqa: F811
    c = cluster(service)
    monkeypatch.setattr(c, "_post", lambda body, token, timeout=None: (503, {"error": "/etc/passwd boom"}))

    with pytest.raises(SqliteUnavailable) as err:
        c.ready(DB)

    assert "passwd" not in err.value.code


def test_control_calls_have_a_short_read_timeout(monkeypatch, service):  # noqa: F811
    from modules.environments import sqlite_provisioner as sp  # noqa: PLC0415

    seen = []
    c = cluster(service)
    monkeypatch.setattr(
        c, "_post", lambda body, token, timeout=None: seen.append((body["op"], timeout)) or (200, {"ready": True})
    )

    c.ready(DB)

    assert seen == [("ready", sp.CONTROL_TIMEOUT)] and sp.CONTROL_TIMEOUT < sp.WORK_TIMEOUT
