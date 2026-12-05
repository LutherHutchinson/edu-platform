import os
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path

import ledger
import psycopg
import pytest
import snapshot
import submit
from conftest import (
    Background,
    assert_clean_failure,
    fingerprint,
    leftovers,
    owners,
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


def test_c10_reset_during_copy_conflicts(pg, send, work, monkeypatch):
    seen = []
    spy(monkeypatch, "take", before=lambda *args: seen.append(error_of(lambda: submit.reset(pg, work.name, 1))))
    outcome = Background(lambda: send(work)).wait(90)
    assert [type(err) for err in seen] == [submit.Conflict]
    assert outcome.result == "succeeded"
    assert ledger.environment(work.name) == (work.env.db, 1)


def test_c10_reset_during_drain_conflicts(pg, send, work, monkeypatch):
    seen = []

    def reset(*args):
        if not seen:
            seen.append(error_of(lambda: submit.reset(pg, work.name, 1)))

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
    copied = spy(monkeypatch, "take", before=lambda *args: ledger.rows(BUMP, work.name))
    assert send(work) == "failed"
    assert copied
    assert ledger.submissions(work.attempt) == []


def test_c10_commit_waits_for_concurrent_generation_change(pg, work):
    op = submit.accept(pg, work.attempt, "k1")
    snap = submit.take(pg, work.env.db)
    snapshot.freeze(pg, work.env.db, op)
    try:
        with ledger.app(autocommit=False) as other:
            other.execute(BUMP, [work.name])
            call = Background(lambda: submit.commit(op, snap))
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


def test_c11_late_commit_of_failed_operation_rejected(pg, work):
    old = submit.accept(pg, work.attempt, "k1")
    snap = submit.take(pg, work.env.db)
    submit.fail(old)
    submit.accept(pg, work.attempt, "k2")
    with pytest.raises(submit.Conflict):
        submit.commit(old, snap)
    assert ledger.submissions(work.attempt) == []


def kill_worker(pg, op, point):
    env = os.environ | {
        "POC_CRASH": point,
        "POC_PROVISIONER_PASSWORD": pg._password,
        "POC_APP_PASSWORD": ledger._PASSWORD,
    }
    done = subprocess.run([sys.executable, "worker.py", "run", str(op)], cwd=ROOT, env=env, timeout=90)
    assert done.returncode == -signal.SIGKILL


POINTS = [
    "mid_freeze",
    "mid_rename",
    "after_freeze",
    "after_clone",
    "mid_reassign",
    "before_ready",
    "after_copy",
    "after_commit",
    "after_fail",
]


@pytest.mark.parametrize("point", POINTS)
def test_b12_ac_009_16_redelivery_after_kill(pg, work, point):
    submit.cleanup(pg)
    state = fingerprint(work.env.db)
    before = leftovers()
    op = submit.accept(pg, work.attempt, "k1")
    kill_worker(pg, op, point)
    with pytest.raises(psycopg.OperationalError):
        student(work.env).close()
    outcome = submit.run(pg, op)
    submit.cleanup(pg)
    if point == "after_fail":
        assert outcome == "failed"
        assert leftovers() == before
        assert_clean_failure(work)
        return
    assert outcome == "succeeded"
    [(_, _, snap)] = ledger.submissions(work.attempt)
    assert leftovers() - before == {("db", snap), ("role", snap)}
    assert ledger.rows("SELECT ref FROM artifact WHERE attempt = %s", work.attempt) == [(snap,)]
    assert ledger.rows("SELECT count(*) FROM outbox WHERE attempt = %s", work.attempt) == [(1,)]
    run_sql(work.env, "CREATE TABLE agro.after (n int)")
    copy = submit.check_copy(pg, work.attempt)
    assert fingerprint(copy.db) == state
    assert owners(copy.db) == {copy.role}


@pytest.mark.parametrize("copy_fails", [False, True])
def test_b12_failed_unfreeze_is_repeated(pg, work, monkeypatch, copy_fails):
    original = snapshot.unfreeze
    calls = []

    def flaky(*args):
        calls.append(args)
        if len(calls) == 1:
            raise psycopg.OperationalError("control channel is down")
        original(*args)

    def broken(*args):
        raise snapshot.CopyFailed("injected")

    monkeypatch.setattr(snapshot, "unfreeze", flaky)
    if copy_fails:
        monkeypatch.setattr(snapshot, "take", broken)
    op = submit.accept(pg, work.attempt, "k1")
    error_of(lambda: submit.run(pg, op))
    assert calls
    assert submit.run(pg, op) == ("failed" if copy_fails else "succeeded")
    run_sql(work.env, "CREATE TABLE agro.after (n int)")
