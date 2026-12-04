import contextlib
import os
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path

import cluster
import ledger
import psycopg
import pytest
import snapshot
import storage
import submit
from conftest import (
    Background,
    actual_name,
    assert_clean_failure,
    leftovers,
    run_sql,
    spy,
    student,
    wait_active,
)

ROOT = Path(__file__).parent.parent


def error_of(call):
    try:
        call()
    except Exception as err:
        return err


def test_c10_reset_during_dump_conflicts(pg, store, send, work, monkeypatch):
    seen = []
    spy(monkeypatch, "dump", before=lambda *args: seen.append(error_of(lambda: submit.reset(pg, store, work.name, 1))))
    outcome = Background(lambda: send(work)).wait(90)
    assert [type(err) for err in seen] == [submit.Conflict]
    assert outcome.result == "succeeded"
    assert ledger.environment(work.name) == (work.env.db, 1)


def test_c10_reset_during_drain_conflicts(pg, store, send, work, monkeypatch):
    seen = []

    def reset(*args):
        if not seen:
            seen.append(error_of(lambda: submit.reset(pg, store, work.name, 1)))

    spy(monkeypatch, "terminate", before=reset)
    monkeypatch.setattr(snapshot, "DRAIN_TIMEOUT", 0.5)
    writer = Background(lambda: run_sql(work.env, "SELECT pg_sleep(10) /* c10 */"))
    wait_active(work.env.db, "c10")
    outcome = Background(lambda: send(work)).wait(90)
    writer.wait()
    assert [type(err) for err in seen] == [submit.Conflict]
    assert outcome.result == "succeeded"


BUMP = "UPDATE environment SET generation = 2 WHERE name = %s"


def test_c10_ac_006_07_old_generation_is_not_committed(send, work, monkeypatch):
    dumped = spy(monkeypatch, "dump", before=lambda *args: ledger.rows(BUMP, work.name))
    assert send(work) == "failed"
    assert dumped
    assert ledger.submissions(work.attempt) == []


def test_c10_commit_waits_for_concurrent_generation_change(pg, store, work):
    op = submit.accept(pg, work.attempt, "k1")
    manifest = submit.take(pg, store, work.env.db)
    snapshot.freeze(pg, work.env.db, op)
    try:
        with ledger.app(autocommit=False) as other:
            other.execute(BUMP, [work.name])
            call = Background(lambda: submit.commit(store, op, manifest))
            time.sleep(0.5)
            other.commit()
        error = call.wait().error
    finally:
        snapshot.unfreeze(pg, work.env.db, op)
    assert isinstance(error, submit.Conflict) and str(error) == "generation"
    assert ledger.submissions(work.attempt) == []


def test_c11_second_operation_cannot_take_over_freeze(pg, work):
    first, second = uuid.uuid4(), uuid.uuid4()
    snapshot.freeze(pg, work.env.db, first)
    try:
        with pytest.raises(snapshot.SnapshotError):
            snapshot.freeze(pg, work.env.db, second)
        snapshot.unfreeze(pg, work.env.db, second)
        with pytest.raises(psycopg.Error):
            student(work.env).close()
    finally:
        snapshot.unfreeze(pg, work.env.db, first)
    run_sql(work.env, "SELECT 1")


def test_c11_stale_unfreeze_keeps_new_freeze(pg, work):
    old, new = uuid.uuid4(), uuid.uuid4()
    snapshot.freeze(pg, work.env.db, old)
    snapshot.unfreeze(pg, work.env.db, old)
    snapshot.freeze(pg, work.env.db, new)
    try:
        snapshot.unfreeze(pg, work.env.db, old)
        with pytest.raises(psycopg.Error):
            run_sql(work.env, "CREATE TABLE agro.leak (n int)")
    finally:
        snapshot.unfreeze(pg, work.env.db, new)
    run_sql(work.env, "SELECT 1")


def test_c11_late_commit_of_failed_operation_rejected(pg, store, work):
    old = submit.accept(pg, work.attempt, "k1")
    manifest = submit.take(pg, store, work.env.db)
    submit.fail(old)
    submit.accept(pg, work.attempt, "k2")
    with pytest.raises(submit.Conflict):
        submit.commit(store, old, manifest)
    assert ledger.submissions(work.attempt) == []


def kill_worker(pg, store, op, point):
    env = os.environ | {
        "POC_CRASH": point,
        "POC_PROVISIONER_PASSWORD": pg._password,
        "POC_APP_PASSWORD": ledger._PASSWORD,
    }
    done = subprocess.run([sys.executable, "worker.py", str(store.root), str(op)], cwd=ROOT, env=env, timeout=90)
    assert done.returncode == -signal.SIGKILL


POINTS = [
    "mid_freeze",
    "mid_rename",
    "after_freeze",
    "after_dump",
    "before_seal",
    "after_seal",
    "after_commit",
    "after_fail",
]


@pytest.mark.parametrize("point", POINTS)
def test_b12_ac_009_16_redelivery_after_kill(pg, store, work, point):
    op = submit.accept(pg, work.attempt, "k1")
    kill_worker(pg, store, op, point)
    with pytest.raises(psycopg.OperationalError):
        student(work.env).close()
    outcome = submit.run(pg, store, op)
    if outcome == "failed":
        assert_clean_failure(work)
        return
    assert outcome == "succeeded" and point != "after_fail"
    assert len([m for m in store.sealed() if m["db"] == work.env.db]) == 1
    assert len(ledger.submissions(work.attempt)) == 1
    assert ledger.rows("SELECT count(*) FROM artifact WHERE attempt = %s", work.attempt) == [(1,)]
    assert ledger.rows("SELECT count(*) FROM outbox WHERE attempt = %s", work.attempt) == [(1,)]
    run_sql(work.env, "CREATE TABLE agro.after (n int)")


@pytest.mark.parametrize("dump_fails", [False, True])
def test_b12_failed_unfreeze_is_repeated(pg, store, work, monkeypatch, dump_fails):
    original = snapshot.unfreeze
    calls = []

    def flaky(*args):
        calls.append(args)
        if len(calls) == 1:
            raise psycopg.OperationalError("control channel is down")
        original(*args)

    def broken(*args):
        raise snapshot.DumpFailed("injected")

    monkeypatch.setattr(snapshot, "unfreeze", flaky)
    if dump_fails:
        monkeypatch.setattr(snapshot, "dump", broken)
    op = submit.accept(pg, work.attempt, "k1")
    error_of(lambda: submit.run(pg, store, op))
    assert calls
    assert submit.run(pg, store, op) == ("failed" if dump_fails else "succeeded")
    run_sql(work.env, "CREATE TABLE agro.after (n int)")


def assert_nothing_published(store, work):
    assert_clean_failure(work)
    assert [m for m in store.sealed() if m["db"] == work.env.db] == []


def overwrite(path, data):
    path.chmod(0o644)
    path.write_bytes(data)


def test_b13_truncated_dump_is_not_sealed(store, send, work, monkeypatch):
    dumped = spy(monkeypatch, "dump", after=lambda pg, db, path: os.truncate(path, path.stat().st_size // 2))
    assert send(work) == "failed"
    assert dumped
    assert_nothing_published(store, work)


def test_b13_object_changed_before_seal(store, send, work, monkeypatch):
    original = storage.Store.add
    added = []

    def damaged(self, manifest, name, path):
        added.append(original(self, manifest, name, path))
        overwrite(self.object(added[-1]), b"damaged")
        return added[-1]

    monkeypatch.setattr(storage.Store, "add", damaged)
    assert send(work) == "failed"
    assert added
    assert_nothing_published(store, work)


def test_b13_oversized_dump_is_not_sealed(store, send, work, monkeypatch):
    monkeypatch.setattr(snapshot, "MAX_DUMP", 1024)
    dumped = spy(monkeypatch, "dump")
    assert send(work) == "failed"
    assert dumped
    assert_nothing_published(store, work)


def test_b13_dump_timeout_is_not_sealed(pg, store, work, monkeypatch):
    monkeypatch.setattr(snapshot, "DUMP_TIMEOUT", 3)
    op = submit.accept(pg, work.attempt, "k1")
    query = "SELECT count(*) FROM pg_stat_activity WHERE datname = %s AND application_name = 'pg_dump'"
    with cluster.admin() as watcher, contextlib.ExitStack() as held:

        def lock(*args):
            conn = held.enter_context(cluster.admin(actual_name(work.env.db)))
            held.enter_context(conn.transaction())
            conn.execute("LOCK TABLE agro.reading IN ACCESS EXCLUSIVE MODE")

        dumped = spy(monkeypatch, "dump", before=lock)
        assert submit.run(pg, store, op) == "failed"
        # проверка при удержанной блокировке: после неё зависший дамп мог бы незаметно доработать
        deadline = time.monotonic() + 3
        while watcher.execute(query, [work.env.db + snapshot.FROZEN_SUFFIX]).fetchone() != (0,):
            assert time.monotonic() < deadline, "pg_dump backend is still alive"
            time.sleep(0.1)
    assert dumped
    # посторонняя сессия не давала вернуть имя базы, следующая доставка это доделывает
    assert submit.run(pg, store, op) == "failed"
    assert_nothing_published(store, work)


def test_b13_replaced_object_is_not_restored(pg, store, send, work):
    assert send(work) == "succeeded"
    manifest = ledger.submissions(work.attempt)[0][2]
    other = pg.create_env()
    run_sql(other, "CREATE TABLE agro.foreign_data (n int)")
    foreign = store.fetch(submit.take(pg, store, other.db), submit.DUMP).read_bytes()
    overwrite(store.fetch(manifest, submit.DUMP), foreign)
    before = leftovers()
    with pytest.raises(storage.Broken):
        submit.check_copy(pg, store, work.attempt)
    assert leftovers() == before


def test_b13_truncated_dump_is_not_restored(pg, work, tmp_path):
    path = tmp_path / "db.dump"
    snapshot.dump(pg, work.env.db, path)
    os.truncate(path, path.stat().st_size // 2)
    before = leftovers()
    with pytest.raises(snapshot.RestoreFailed):
        snapshot.restore(pg, path)
    assert leftovers() == before
