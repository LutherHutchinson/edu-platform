"""Наивная версия для RED: без токена и проверки generation."""

import os
import signal
import tempfile
import uuid
from pathlib import Path

import cluster
import ledger
import snapshot

DUMP = "db.dump"


class Conflict(Exception):
    pass


def accept(pg, attempt, key):
    with ledger.app(autocommit=False) as conn:
        query = "SELECT environment, status FROM attempt WHERE id = %s FOR UPDATE"
        name, status = conn.execute(query, [attempt]).fetchone()
        known = conn.execute("SELECT id FROM operation WHERE attempt = %s AND key = %s", [attempt, key]).fetchone()
        if known:
            return known[0]
        if status != "in_progress":
            raise Conflict("attempt")
        db, generation = ledger.environment(name)
        if _open_transaction(pg, db):
            raise Conflict("session_open")
        op = uuid.uuid4()
        conn.execute(
            "INSERT INTO operation VALUES (%s, %s, %s, %s, %s, 'running')",
            [op, attempt, key, generation, ledger.ENGINE_VERSION],
        )
        conn.execute("UPDATE attempt SET status = 'submitting' WHERE id = %s", [attempt])
        return op


def run(pg, store, op):
    """Шаги worker после accept, повторная доставка вызывает снова."""
    attempt, status, name = ledger.rows(
        "SELECT o.attempt, o.status, a.environment FROM operation o JOIN attempt a ON a.id = o.attempt WHERE o.id = %s",
        op,
    )[0]
    if status != "running":
        return status
    db, _ = ledger.environment(name)
    try:
        snapshot.freeze(pg, db, op)
        _crash("after_freeze")
        manifest = take(pg, store, db)
        _crash("after_seal")
        commit(store, op, manifest)
        _crash("after_commit")
    except snapshot.SnapshotError:
        fail(op)
        return "failed"
    finally:
        snapshot.unfreeze(pg, db, op)
    return "succeeded"


def take(pg, store, db):
    """Дамп базы в запечатанный манифест."""
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / DUMP
        snapshot.dump(pg, db, path)
        _crash("after_dump")
        manifest = store.create(db=db, engine_version=ledger.ENGINE_VERSION)
        store.add(manifest, DUMP, path)
    store.seal(manifest)
    return manifest


def commit(store, op, manifest):
    sha = store.read(manifest)["entries"][DUMP]
    with ledger.app(autocommit=False) as conn:
        query = "SELECT attempt, key, generation, engine_version FROM operation WHERE id = %s"
        attempt, key, generation, version = conn.execute(query, [op]).fetchone()
        conn.execute(
            "INSERT INTO submission VALUES (%s, %s, %s, %s, %s, %s)",
            [attempt, key, op, generation, version, manifest],
        )
        conn.execute("INSERT INTO artifact VALUES (%s, 'db_snapshot', %s)", [attempt, sha])
        conn.execute("INSERT INTO outbox (kind, attempt) VALUES ('SubmissionAccepted', %s)", [attempt])
        conn.execute("UPDATE attempt SET status = 'submitted' WHERE id = %s", [attempt])
        conn.execute("UPDATE operation SET status = 'succeeded' WHERE id = %s", [op])


def fail(op):
    ledger.rows("UPDATE operation SET status = 'failed' WHERE id = %s", op)
    ledger.rows(
        "UPDATE attempt SET status = 'in_progress' WHERE id = (SELECT attempt FROM operation WHERE id = %s)", op
    )


def check_copy(pg, store, attempt):
    manifest = ledger.submissions(attempt)[0][2]
    return snapshot.restore(pg, store.fetch(manifest, DUMP))


def reset(pg, store, name, expected_generation):
    db, generation = ledger.environment(name)
    if generation != expected_generation:
        raise Conflict("version_conflict")
    last = ledger.rows(
        "SELECT s.manifest FROM submission s JOIN attempt a ON a.id = s.attempt"
        " JOIN outbox o ON o.attempt = s.attempt WHERE a.environment = %s ORDER BY o.id DESC LIMIT 1",
        name,
    )
    if last:
        env = snapshot.restore(pg, store.fetch(last[0][0], DUMP), generation + 1)
    else:
        env = pg.create_env(generation + 1)
    pg.drop_env(cluster.Env(db, db, "", generation))
    _move(name, env)
    return env


def archive(pg, store, name):
    """Снимок среды серии, затем удаление базы."""
    db, generation = ledger.environment(name)
    manifest = take(pg, store, db)
    pg.drop_env(cluster.Env(db, db, "", generation))
    return manifest


def reopen(pg, store, name, manifest):
    _, generation = ledger.environment(name)
    env = snapshot.restore(pg, store.fetch(manifest, DUMP), generation + 1)
    _move(name, env)
    return env


def _move(name, env):
    ledger.rows("UPDATE environment SET db = %s, generation = %s WHERE name = %s", env.db, env.generation, name)


def _open_transaction(pg, db):
    query = "SELECT 1 FROM pg_stat_activity WHERE usename = %s AND state LIKE 'idle in transaction%%'"
    with snapshot.control(pg) as conn:
        return conn.execute(query, [db]).fetchone() is not None


def _crash(point):
    if os.environ.get("POC_CRASH") == point:
        os.kill(os.getpid(), signal.SIGKILL)
