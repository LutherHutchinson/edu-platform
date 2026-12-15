"""WORK-M1B-002, срез 3a: административный API и заморозка, критерии S7, S11"""

import threading
import time
from uuid import uuid4

import pytest
from sqlite_server_support import (  # noqa: F401
    CEILINGS,
    DB,
    KEY,
    Service,
    admin,
    admin_cap,
    body,
    call,
    cap,
    execute,
    service,
)

from edu_runner.registry import Registry
from edu_runner.server import make_server

SNAP = "snap_0123456789abcdef"
SCRIPT = "CREATE TABLE t (a, b); INSERT INTO t VALUES (1, 'x'), (2, NULL)"
ENDLESS = "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM c) SELECT count(*) FROM c"
QUOTA = 1024 * 1024


def create(svc, db=DB, generation=1, script=SCRIPT):
    return admin(svc, "create", db_name=db, generation=generation, init_script=script, max_db_bytes=QUOTA)


def test_a_created_database_serves_queries(service):  # noqa: F811
    status, reply = create(service)

    assert (status, reply) == (200, {"status": "created"})
    _, (_, res) = execute(service, "SELECT a, b FROM t ORDER BY a")
    assert res["rows"] == [[1, "x"], [2, None]]


def test_a_repeated_create_says_exists(service):  # noqa: F811
    create(service)

    assert create(service) == (200, {"status": "exists"})


def test_a_failed_script_is_a_clear_refusal(service):  # noqa: F811
    status, reply = create(service, script="INSERT INTO nope VALUES (1)")

    assert status == 422 and reply["error"] == "script_failed"


def test_ready_size_catalog_and_drop(service):  # noqa: F811
    create(service)

    assert admin(service, "ready", db_name=DB, generation=1) == (200, {"ready": True})
    size = admin(service, "size", db_name=DB, generation=1)[1]["size"]
    assert size > 0
    assert admin(service, "catalog", db_name=DB, generation=1) == (200, {"tables": {"t": ["a", "b"]}})
    assert admin(service, "drop", db_name=DB, generation=1) == (200, {"status": "dropped"})
    assert admin(service, "ready", db_name=DB, generation=1) == (200, {"ready": False})
    assert admin(service, "size", db_name=DB, generation=1)[0] == 404


def test_the_quota_is_clamped_by_the_runner_ceiling(tmp_path):
    svc = Service(tmp_path, ceilings={**CEILINGS, "max_db_bytes": 64 * 1024})
    try:
        fill = (
            "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM c WHERE x < 5000) SELECT randomblob(900) FROM c"
        )
        status, reply = admin(
            svc,
            "create",
            db_name=DB,
            generation=1,
            init_script=f"CREATE TABLE t (a); INSERT INTO t {fill}",
            max_db_bytes=10**12,
        )

        assert status == 422, reply
    finally:
        svc.close()


def test_an_execution_token_does_not_open_the_admin_api(service):  # noqa: F811
    eid = str(uuid4())
    fields = {"op": "ready", "db_name": DB, "generation": 1}

    status, reply = call(service.url, "POST", "/v1/admin", cap(eid), fields)

    assert (status, reply) == (401, {"error": "invalid_capability"})


def test_an_admin_token_does_not_start_executions(service):  # noqa: F811
    service.database()
    eid = str(uuid4())

    status, _ = call(service.url, "POST", "/v1/executions", admin_cap("ready", db_name=DB, generation=1), body(eid))

    assert status == 401


def test_an_expired_or_foreign_key_admin_token_is_refused(service):  # noqa: F811
    fields = {"op": "ready", "db_name": DB, "generation": 1}

    expired = admin_cap("ready", ttl=-1, db_name=DB, generation=1)
    foreign = admin_cap("ready", key=b"x" * 32, db_name=DB, generation=1)

    assert call(service.url, "POST", "/v1/admin", expired, fields)[0] == 401
    assert call(service.url, "POST", "/v1/admin", foreign, fields)[0] == 401
    assert call(service.url, "POST", "/v1/admin", None, fields)[0] == 401


def test_a_token_for_another_operation_is_refused(service):  # noqa: F811
    status, reply = admin(service, "drop", token_op="ready", db_name=DB, generation=1)

    assert (status, reply) == (403, {"error": "capability_mismatch"})


@pytest.mark.parametrize(
    "claims", [{"db_name": "env_ffffffffffffffff", "generation": 1}, {"db_name": DB, "generation": 2}]
)
def test_a_token_for_another_database_or_generation_is_refused(service, claims):  # noqa: F811
    token = admin_cap("drop", **claims)

    status, reply = call(service.url, "POST", "/v1/admin", token, {"op": "drop", "db_name": DB, "generation": 1})

    assert (status, reply) == (403, {"error": "capability_mismatch"})


@pytest.mark.parametrize(
    "fields",
    [
        {"op": "format_disk", "db_name": DB, "generation": 1},
        {"op": "ready", "db_name": DB},
        {"op": "ready", "db_name": DB, "generation": 1, "path": "/etc"},
        {"op": "create", "db_name": DB, "generation": 1, "init_script": "", "max_db_bytes": 1},
        {"op": "create", "db_name": DB, "generation": 1, "init_script": "x", "max_db_bytes": 0},
        {"op": "ready", "db_name": "../x", "generation": 1},
        {"op": "ready", "db_name": DB, "generation": True},
    ],
)
def test_a_malformed_admin_request_is_refused(service, fields):  # noqa: F811
    token = admin_cap(fields["op"], **{k: fields[k] for k in ("db_name", "generation") if k in fields})

    status, _ = call(service.url, "POST", "/v1/admin", token, fields)

    assert status in (400, 403)


def test_the_postgres_runner_has_no_admin_route(tmp_path):
    registry = Registry(str(tmp_path / "r.sqlite"))
    server = make_server(("127.0.0.1", 0), KEY, registry, object(), engine="postgresql", version="18")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{server.server_address[1]}"
        token = admin_cap("ready", db_name=DB, generation=1)

        status, _ = call(url, "POST", "/v1/admin", token, {"op": "ready", "db_name": DB, "generation": 1})

        assert status == 404
    finally:
        server.shutdown()
        server.server_close()


def test_a_frozen_database_blocks_new_queries_and_unfreeze_returns_them(service):  # noqa: F811
    create(service)

    assert admin(service, "freeze", db_name=DB, generation=1) == (200, {"status": "frozen"})
    _, (status, reply) = execute(service, "SELECT 1")
    assert (status, reply) == (409, {"error": "environment_blocked"})
    assert admin(service, "unfreeze", db_name=DB, generation=1) == (200, {"status": "unfrozen"})
    assert execute(service, "SELECT 1")[1][1]["status"] == "succeeded"


def test_another_database_is_not_blocked_by_a_freeze(service):  # noqa: F811
    create(service)
    create(service, db="env_fedcba9876543210")
    admin(service, "freeze", db_name=DB, generation=1)

    _, (_, reply) = execute(service, "SELECT 1", db="env_fedcba9876543210")

    assert reply["status"] == "succeeded"


def test_a_freeze_waits_for_a_running_query_and_fails_if_it_does_not_end(service):  # noqa: F811
    create(service)
    eid = str(uuid4())
    limits = {"timeout_ms": 2000, "max_rows": 1, "max_bytes": 1000}
    call(service.url, "POST", "/v1/executions", cap(eid), body(eid, sql=ENDLESS, wait_ms=0, limits=limits))
    time.sleep(0.3)
    service.executor.freeze_wait = 0.2

    status, reply = admin(service, "freeze", db_name=DB, generation=1)

    assert (status, reply) == (409, {"error": "busy"})
    assert execute(service, "SELECT 1", eid=str(uuid4()))[1][0] in (200, 202)


def test_a_freeze_succeeds_after_the_query_ended(service):  # noqa: F811
    create(service)
    execute(service, "SELECT 1")

    assert admin(service, "freeze", db_name=DB, generation=1)[0] == 200


def test_a_snapshot_needs_the_freeze(service):  # noqa: F811
    create(service)

    status, reply = admin(service, "take", db_name=DB, generation=1, snapshot=SNAP, max_db_bytes=QUOTA)

    assert (status, reply) == (409, {"error": "not_frozen"})


def test_snapshot_restore_and_cleanup_through_the_api(service):  # noqa: F811
    create(service)
    admin(service, "freeze", db_name=DB, generation=1)

    status, reply = admin(service, "take", db_name=DB, generation=1, snapshot=SNAP, max_db_bytes=QUOTA)
    assert status == 200 and reply["size"] > 0
    assert admin(service, "leftovers") == (200, {"names": [SNAP]})
    other = "env_fedcba9876543210"
    status, reply = admin(service, "restore", db_name=other, generation=1, snapshot=SNAP, max_db_bytes=QUOTA)
    assert status == 200 and reply["size"] > 0
    _, (_, res) = execute(service, "SELECT count(*) FROM t", db=other)
    assert res["rows"] == [[2]]
    assert admin(service, "drop_snapshot", snapshot=SNAP) == (200, {"status": "dropped"})
    assert admin(service, "leftovers") == (200, {"names": []})


def test_a_restore_without_a_snapshot_is_not_found(service):  # noqa: F811
    status, reply = admin(service, "restore", db_name=DB, generation=1, snapshot=SNAP, max_db_bytes=QUOTA)

    assert (status, reply["error"]) == (404, "snapshot_missing")
