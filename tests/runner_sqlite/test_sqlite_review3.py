"""WORK-M1B-002, срез 3a: находки независимого ревью"""

import os
import sqlite3
import subprocess
import sys
import time

import pytest
from sqlite_server_support import DB, Service, admin, admin_cap, call, execute, service  # noqa: F401

from edu_runner.sqlite.store import Store, StoreError

SNAP = "snap_0123456789abcdef"
QUOTA = 10 * 1024 * 1024
FILL = (
    "WITH RECURSIVE c(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM c WHERE i < 3000) "
    "INSERT INTO t SELECT randomblob(500) FROM c"
)


@pytest.fixture
def store(tmp_path):
    return Store(str(tmp_path / "dbs"))


def kill_in_the_middle_of_a_write(path):
    """Процесс умирает посреди транзакции и оставляет горячий журнал рядом с базой."""
    code = (
        "import sqlite3, os\n"
        f"c = sqlite3.connect({path!r}, isolation_level=None)\n"
        "c.execute('PRAGMA cache_size=5')\n"
        "c.execute('BEGIN'); c.execute('UPDATE t SET a = randomblob(500)')\n"
        "os._exit(0)\n"
    )
    subprocess.run([sys.executable, "-c", code], check=True)
    assert os.path.exists(path + "-journal")


def rows(path, query="SELECT count(*) FROM u"):
    conn = sqlite3.connect(path)
    try:
        return conn.execute(query).fetchall()
    finally:
        conn.close()


def seeded(store):
    store.create(DB, 1, "CREATE TABLE t (a); CREATE TABLE u (x); INSERT INTO u VALUES (1)", QUOTA)
    conn = sqlite3.connect(store.path(DB, 1))
    conn.execute(FILL)
    conn.commit()
    conn.close()


def test_a_restore_does_not_let_an_old_journal_roll_back_the_restored_file(store):
    seeded(store)
    store.create("env_fedcba9876543210", 1, "CREATE TABLE t (a); CREATE TABLE u (x); INSERT INTO u VALUES (1)", QUOTA)
    store.take("env_fedcba9876543210", 1, SNAP, QUOTA)
    kill_in_the_middle_of_a_write(store.path(DB, 1))

    store.restore(SNAP, DB, 1, QUOTA)

    assert not os.path.exists(store.path(DB, 1) + "-journal")
    assert rows(store.path(DB, 1)) == [(1,)]
    assert rows(store.path(DB, 1), "SELECT count(*) FROM t") == [(0,)]
    assert os.path.getsize(store.path(DB, 1)) < 100_000


def test_a_snapshot_after_a_killed_write_rolls_the_journal_back_first(store):
    seeded(store)
    kill_in_the_middle_of_a_write(store.path(DB, 1))

    store.take(DB, 1, SNAP, QUOTA)

    assert rows(store.snapshot_path(SNAP), "SELECT count(*) FROM t") == [(3000,)]


def test_a_catalog_after_a_killed_write_works(store):
    seeded(store)
    kill_in_the_middle_of_a_write(store.path(DB, 1))

    assert store.catalog(DB, 1) == {"t": ["a"], "u": ["x"]}


def test_a_snapshot_really_does_not_run_the_trigger_of_the_student(store):
    store.create(DB, 1, "CREATE TABLE t (a); CREATE TABLE log (x)", QUOTA)
    conn = sqlite3.connect(store.path(DB, 1))
    conn.executescript(
        "INSERT INTO t VALUES (1); CREATE TRIGGER g AFTER UPDATE ON t BEGIN INSERT INTO log VALUES (1); END;"
    )
    conn.commit()
    conn.close()

    store.take(DB, 1, SNAP, QUOTA)

    # источник и копия читаются как есть: ничего не выполнялось ни в одном из них
    assert rows(store.path(DB, 1), "SELECT count(*) FROM log") == [(0,)]
    assert rows(store.snapshot_path(SNAP), "SELECT count(*) FROM log") == [(0,)]
    assert rows(store.snapshot_path(SNAP), "SELECT count(*) FROM t") == [(1,)]


def test_a_slow_init_script_stops_at_the_deadline(store):
    endless = "CREATE TABLE t (a); WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM c) SELECT count(*) FROM c"
    start = time.monotonic()

    with pytest.raises(StoreError) as err:
        store.create(DB, 1, endless, QUOTA, timeout_ms=500)

    assert err.value.code == "script_failed" and time.monotonic() - start < 10
    assert not store.ready(DB, 1)


@pytest.mark.parametrize("raw", ['{"op": []}', '{"op": {"a": 1}}', '{"op": null}', "[" * 100_000, "[]", '"x"', "1"])
def test_a_hostile_admin_body_is_a_400_not_a_dropped_connection(service, raw):  # noqa: F811
    import urllib.error
    import urllib.request

    req = urllib.request.Request(service.url + "/v1/admin", data=raw.encode(), method="POST")
    req.add_header("Authorization", "Bearer " + admin_cap("ready", db_name=DB, generation=1))

    with pytest.raises(urllib.error.HTTPError) as err:
        urllib.request.urlopen(req, timeout=10)

    assert err.value.code == 400


@pytest.mark.parametrize("generation", [True, 1.0])
def test_a_capability_with_another_type_of_the_same_value_is_refused(service, generation):  # noqa: F811
    token = admin_cap("ready", db_name=DB, generation=generation)

    status, _ = call(service.url, "POST", "/v1/admin", token, {"op": "ready", "db_name": DB, "generation": 1})

    assert status == 403


def test_a_freeze_of_a_missing_database_is_refused_and_leaves_no_trace(service):  # noqa: F811
    status, reply = admin(service, "freeze", db_name=DB, generation=1)

    assert (status, reply) == (404, {"error": "missing"})
    assert not service.executor.is_frozen(DB, 1)


def test_a_freeze_expires_if_nobody_lifts_it(service):  # noqa: F811
    service.database()
    service.executor.freeze_ttl = 0.3
    assert admin(service, "freeze", db_name=DB, generation=1)[0] == 200
    assert service.executor.is_frozen(DB, 1)

    time.sleep(0.5)

    assert not service.executor.is_frozen(DB, 1)
    assert execute(service, "SELECT 1")[1][1]["status"] == "succeeded"


def test_the_catalog_reply_is_bounded_in_bytes(store):
    huge = "".join(f'CREATE TABLE "{"t" * 300_000}{i}" (a);' for i in range(10))
    store.create(DB, 1, "CREATE TABLE t (a)", QUOTA)
    conn = sqlite3.connect(store.path(DB, 1))
    conn.executescript(huge)
    conn.commit()
    conn.close()

    tables = store.catalog(DB, 1)

    assert sum(len(name) for name in tables) <= 1_000_000
