"""WORK-M1B-002, срез 3a: хранилище файлов SQLite, критерии S1-S10"""

import os
import sqlite3

import pytest
from edu_runner.sqlite.store import Store, StoreError

DB = "env_0123456789abcdef"
OTHER = "env_fedcba9876543210"
SNAP = "snap_0123456789abcdef"
MB = 1024 * 1024
SCRIPT = "CREATE TABLE t (a INTEGER, b TEXT); INSERT INTO t VALUES (1, 'x'), (2, NULL);"
QUOTA = MB


@pytest.fixture
def store(tmp_path):
    return Store(str(tmp_path / "dbs"))


def rows(path, query="SELECT a, b FROM t ORDER BY a"):
    conn = sqlite3.connect(path)
    try:
        return conn.execute(query).fetchall()
    finally:
        conn.close()


def files(store):
    return sorted(os.path.relpath(os.path.join(d, f), store.root) for d, _, fs in os.walk(store.root) for f in fs)


def test_a_database_is_created_from_the_script(store):
    assert store.create(DB, 1, SCRIPT, QUOTA) == "created"

    assert store.ready(DB, 1) and store.size(DB, 1) > 0
    assert rows(store.path(DB, 1)) == [(1, "x"), (2, None)]
    assert files(store) == [f"{DB}/g1.db"]


def test_a_failed_script_leaves_nothing_and_no_ready_database(store):
    with pytest.raises(StoreError) as err:
        store.create(DB, 1, "CREATE TABLE t (a); INSERT INTO nope VALUES (1)", QUOTA)

    assert err.value.code == "script_failed"
    assert not store.ready(DB, 1)
    assert files(store) == []


def test_a_repeated_create_does_not_touch_a_ready_database(store):
    store.create(DB, 1, SCRIPT, QUOTA)
    conn = sqlite3.connect(store.path(DB, 1))
    conn.execute("INSERT INTO t VALUES (3, 'later')")
    conn.commit()
    conn.close()

    assert store.create(DB, 1, "CREATE TABLE other (x)", QUOTA) == "exists"

    assert rows(store.path(DB, 1))[-1] == (3, "later")


def test_a_stale_unfinished_build_is_replaced(store):
    os.makedirs(os.path.join(store.root, DB))
    with open(os.path.join(store.root, DB, ".build-g1.db"), "wb") as f:
        f.write(b"half")

    store.create(DB, 1, SCRIPT, QUOTA)

    assert files(store) == [f"{DB}/g1.db"]


@pytest.mark.parametrize(
    "script",
    [
        "ATTACH DATABASE '{outside}' AS x",
        "CREATE VIEW v AS SELECT * FROM pragma_database_list",
        "SELECT load_extension('x')",
        "PRAGMA writable_schema = 1",
    ],
)
def test_the_script_runs_under_the_boundary(store, tmp_path, script):
    outside = tmp_path / "outside.db"
    sqlite3.connect(outside).close()
    before = outside.read_bytes()

    with pytest.raises(StoreError) as err:
        store.create(DB, 1, script.format(outside=outside), QUOTA)

    assert err.value.code == "script_failed"
    assert outside.read_bytes() == before and files(store) == []


def test_the_quota_is_applied_to_the_script(store):
    fill = "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM c WHERE x < 5000) SELECT randomblob(900) FROM c"
    script = f"CREATE TABLE t (a); INSERT INTO t {fill};"

    with pytest.raises(StoreError) as err:
        store.create(DB, 1, script, 64 * 1024)

    assert err.value.code in ("script_failed", "limit") and files(store) == []


@pytest.mark.parametrize(
    "db",
    ["../etc", "env_0123456789abcde", "ENV_0123456789ABCDEF", "env_0123456789abcdef/x", "", "snap_0123456789abcdef"],
)
def test_a_bad_database_name_is_refused_before_the_disk(store, db):
    with pytest.raises(StoreError) as err:
        store.create(db, 1, SCRIPT, QUOTA)

    assert err.value.code == "invalid_name" and not os.path.exists(store.root)


@pytest.mark.parametrize("generation", [0, -1, True, 1.5, "1", None, 10**30])
def test_a_bad_generation_is_refused(store, generation):
    with pytest.raises(StoreError) as err:
        store.create(DB, generation, SCRIPT, QUOTA)

    assert err.value.code == "invalid_name"


@pytest.mark.parametrize("snap", ["../x", "env_0123456789abcdef", "snap_xyz", "snap_0123456789abcdef.db", ""])
def test_a_bad_snapshot_name_is_refused(store, snap):
    for call in (lambda: store.drop_snapshot(snap), lambda: store.restore(snap, DB, 1, QUOTA)):
        with pytest.raises(StoreError) as err:
            call()
        assert err.value.code == "invalid_name"


def test_a_drop_is_idempotent_and_leaves_the_neighbours(store):
    store.create(DB, 1, SCRIPT, QUOTA)
    store.create(DB, 2, SCRIPT, QUOTA)
    store.create(OTHER, 1, SCRIPT, QUOTA)
    open(store.path(DB, 1) + "-journal", "wb").close()

    store.drop(DB, 1)
    store.drop(DB, 1)

    assert files(store) == [f"{DB}/g2.db", f"{OTHER}/g1.db"]


def test_a_drop_of_an_unknown_database_is_fine(store):
    store.drop(DB, 7)

    assert not store.ready(DB, 7)


def test_the_catalog_lists_tables_and_columns_without_service_tables(store):
    store.create(DB, 1, "CREATE TABLE t (a, b); CREATE TABLE u (c); CREATE INDEX i ON t (a)", QUOTA)

    assert store.catalog(DB, 1) == {"t": ["a", "b"], "u": ["c"]}


def test_the_catalog_survives_hostile_schema_objects(store):
    store.create(DB, 1, "CREATE TABLE t (a)", QUOTA)
    conn = sqlite3.connect(store.path(DB, 1))
    conn.executescript(
        "CREATE VIEW v AS SELECT sqlite_version() AS x; "
        "CREATE TRIGGER g AFTER INSERT ON t BEGIN INSERT INTO t VALUES (1); END;"
    )
    conn.commit()
    conn.close()

    assert "t" in store.catalog(DB, 1)


def test_the_size_of_a_missing_database_is_an_error(store):
    with pytest.raises(StoreError) as err:
        store.size(DB, 1)

    assert err.value.code == "missing"


def test_a_snapshot_equals_the_source_and_leaves_no_temporary_files(store):
    store.create(DB, 1, SCRIPT, QUOTA)

    size = store.take(DB, 1, SNAP, QUOTA)

    assert size > 0 and rows(store.snapshot_path(SNAP)) == [(1, "x"), (2, None)]
    assert store.leftovers() == {SNAP}
    assert files(store) == sorted([f"snapshots/{SNAP}.db", f"{DB}/g1.db"])


def test_a_snapshot_does_not_run_the_schema_of_the_student(store):
    store.create(DB, 1, "CREATE TABLE t (a); CREATE TABLE log (x)", QUOTA)
    conn = sqlite3.connect(store.path(DB, 1))
    conn.executescript(
        "CREATE TRIGGER g AFTER INSERT ON t BEGIN INSERT INTO log VALUES ('fired'); END; "
        "CREATE VIEW v AS SELECT sqlite_version();"
    )
    conn.commit()
    conn.close()

    store.take(DB, 1, SNAP, QUOTA)

    assert rows(store.snapshot_path(SNAP), "SELECT count(*) FROM log") == [(0,)]


def test_a_snapshot_over_the_quota_is_refused_without_a_file(store):
    store.create(DB, 1, SCRIPT, QUOTA)

    with pytest.raises(StoreError) as err:
        store.take(DB, 1, SNAP, 1024)

    assert err.value.code == "too_large" and store.leftovers() == set()
    assert [f for f in files(store) if "snapshots" in f] == []


def test_a_snapshot_of_a_missing_database_is_refused(store):
    with pytest.raises(StoreError) as err:
        store.take(DB, 1, SNAP, QUOTA)

    assert err.value.code == "missing"


def test_a_repeated_snapshot_replaces_an_unfinished_one(store):
    store.create(DB, 1, SCRIPT, QUOTA)
    os.makedirs(os.path.join(store.root, "snapshots"), exist_ok=True)
    with open(os.path.join(store.root, "snapshots", f".tmp-{SNAP}.db"), "wb") as f:
        f.write(b"half")

    store.take(DB, 1, SNAP, QUOTA)
    store.take(DB, 1, SNAP, QUOTA)

    assert store.leftovers() == {SNAP}
    assert not [f for f in files(store) if ".tmp-" in f]


def test_a_restore_replaces_the_target_with_the_snapshot_copy(store):
    store.create(DB, 1, SCRIPT, QUOTA)
    store.take(DB, 1, SNAP, QUOTA)
    store.create(OTHER, 2, "CREATE TABLE t (a, b); INSERT INTO t VALUES (99, 'old')", QUOTA)

    size = store.restore(SNAP, OTHER, 2, QUOTA)
    again = store.restore(SNAP, OTHER, 2, QUOTA)

    assert size == again > 0
    assert rows(store.path(OTHER, 2)) == [(1, "x"), (2, None)]
    assert rows(store.snapshot_path(SNAP)) == [(1, "x"), (2, None)]


def test_a_restore_without_a_snapshot_keeps_the_target(store):
    store.create(DB, 1, SCRIPT, QUOTA)

    with pytest.raises(StoreError) as err:
        store.restore(SNAP, DB, 1, QUOTA)

    assert err.value.code == "snapshot_missing" and rows(store.path(DB, 1)) == [(1, "x"), (2, None)]


def test_a_restore_over_the_quota_is_refused_and_keeps_the_target(store):
    store.create(DB, 1, SCRIPT, QUOTA)
    store.take(DB, 1, SNAP, QUOTA)
    store.create(OTHER, 1, "CREATE TABLE t (a, b); INSERT INTO t VALUES (5, 'keep')", QUOTA)

    with pytest.raises(StoreError) as err:
        store.restore(SNAP, OTHER, 1, 1024)

    assert err.value.code == "too_large" and rows(store.path(OTHER, 1)) == [(5, "keep")]


def test_a_snapshot_is_dropped_idempotently(store):
    store.create(DB, 1, SCRIPT, QUOTA)
    store.take(DB, 1, SNAP, QUOTA)

    store.drop_snapshot(SNAP)
    store.drop_snapshot(SNAP)

    assert store.leftovers() == set()


def test_leftovers_ignore_foreign_files(store):
    store.create(DB, 1, SCRIPT, QUOTA)
    os.makedirs(os.path.join(store.root, "snapshots"), exist_ok=True)
    open(os.path.join(store.root, "snapshots", "notes.txt"), "w").close()
    open(os.path.join(store.root, "snapshots", "snap_zz.db"), "w").close()

    assert store.leftovers() == set()


def test_a_symlinked_database_is_not_followed_by_a_drop_or_snapshot(store, tmp_path):
    outside = tmp_path / "outside.db"
    sqlite3.connect(outside).close()
    os.makedirs(os.path.join(store.root, DB))
    os.symlink(outside, store.path(DB, 1))

    with pytest.raises(StoreError):
        store.take(DB, 1, SNAP, QUOTA)
    store.drop(DB, 1)

    assert outside.exists()
