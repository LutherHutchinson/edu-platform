"""Шаги отправки, сброса и архивации среды."""

import contextlib
import logging
import tempfile
import uuid
from pathlib import Path

import cluster
import ledger
import psycopg
import snapshot
import storage

DUMP = "db.dump"

log = logging.getLogger(__name__)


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
    with _exclusive(op):
        attempt, status, generation, name = ledger.rows(
            "SELECT o.attempt, o.status, o.generation, a.environment FROM operation o"
            " JOIN attempt a ON a.id = o.attempt WHERE o.id = %s",
            op,
        )[0]
        db, current = ledger.environment(name)
        if status != "running":
            _release(pg, db, op)
            return status
        try:
            if current != generation:
                raise Conflict("generation")
            snapshot.freeze(pg, db, op)
            snapshot.crash("after_freeze")
            manifest = op.hex
            # запечатанный манифест этой операции снят под той же заморозкой, второй дамп не нужен
            if not store.is_sealed(manifest):
                take(pg, store, db, manifest)
            snapshot.crash("after_seal")
            commit(store, op, manifest)
            snapshot.crash("after_commit")
            status = "succeeded"
        except (snapshot.SnapshotError, storage.Broken, Conflict) as err:
            log.warning("submission failed: operation=%s err=%r", op, err)
            fail(op)
            status = "failed"
        finally:
            _release(pg, db, op)
        return status


def take(pg, store, db, manifest=None):
    """Дамп базы в запечатанный манифест."""
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / DUMP
        snapshot.dump(pg, db, path)
        snapshot.crash("after_dump")
        snapshot.verify(pg, path)
        manifest = store.create(manifest, db=db, engine_version=ledger.ENGINE_VERSION)
        store.add(manifest, DUMP, path)
        snapshot.crash("before_seal")
    store.seal(manifest)
    return manifest


def commit(store, op, manifest):
    if not store.is_sealed(manifest):
        raise Conflict("manifest")
    sha = store.read(manifest)["entries"][DUMP]
    with ledger.app(autocommit=False) as conn:
        query = "SELECT attempt, key, generation, engine_version, status FROM operation WHERE id = %s FOR UPDATE"
        attempt, key, generation, version, status = conn.execute(query, [op]).fetchone()
        if status != "running":
            raise Conflict("operation")
        query = (
            "SELECT e.generation FROM environment e JOIN attempt a ON a.environment = e.name"
            " WHERE a.id = %s FOR UPDATE OF e"
        )
        if conn.execute(query, [attempt]).fetchone()[0] != generation:
            raise Conflict("generation")
        conn.execute(
            "INSERT INTO submission VALUES (%s, %s, %s, %s, %s, %s)",
            [attempt, key, op, generation, version, manifest],
        )
        conn.execute("INSERT INTO artifact VALUES (%s, 'db_snapshot', %s)", [attempt, sha])
        conn.execute("INSERT INTO outbox (kind, attempt) VALUES ('SubmissionAccepted', %s)", [attempt])
        conn.execute("UPDATE attempt SET status = 'submitted' WHERE id = %s", [attempt])
        conn.execute("UPDATE operation SET status = 'succeeded' WHERE id = %s", [op])


def fail(op):
    with ledger.app(autocommit=False) as conn:
        query = "UPDATE operation SET status = 'failed' WHERE id = %s AND status = 'running' RETURNING attempt"
        if row := conn.execute(query, [op]).fetchone():
            conn.execute("UPDATE attempt SET status = 'in_progress' WHERE id = %s", [row[0]])
    snapshot.crash("after_fail")


@contextlib.contextmanager
def _exclusive(op):
    # блокировка живёт вместе с соединением: после гибели worker она снимается сама
    with ledger.app() as conn:
        if not conn.execute("SELECT pg_try_advisory_lock(hashtext(%s))", [str(op)]).fetchone()[0]:
            raise Conflict("operation is running")
        yield


def _release(pg, db, token):
    try:
        snapshot.unfreeze(pg, db, token)
    except psycopg.Error as err:
        # исход операции уже записан, unfreeze повторит следующая доставка
        log.warning("unfreeze failed: db=%s token=%s err=%r", db, token, err)


def check_copy(pg, store, attempt):
    manifest = ledger.submissions(attempt)[0][2]
    return snapshot.restore(pg, store.fetch(manifest, DUMP))


def reset(pg, store, name, expected_generation):
    token = uuid.uuid4()
    db = _claim(name, expected_generation, token)
    try:
        last = ledger.rows(
            "SELECT s.manifest FROM submission s JOIN attempt a ON a.id = s.attempt"
            " JOIN outbox o ON o.attempt = s.attempt WHERE a.environment = %s ORDER BY o.id DESC LIMIT 1",
            name,
        )
        if last:
            env = snapshot.restore(pg, store.fetch(last[0][0], DUMP), expected_generation + 1)
        else:
            env = pg.create_env(expected_generation + 1)
        pg.drop_env(cluster.Env(db, db, "", expected_generation))
        _move(name, env)
    finally:
        ledger.rows("UPDATE environment SET frozen_by = NULL WHERE name = %s AND frozen_by = %s", name, token)
    return env


def archive(pg, store, name):
    """Снимок среды серии, затем удаление базы."""
    db, generation = ledger.environment(name)
    token = uuid.uuid4()
    try:
        snapshot.freeze(pg, db, token)
        manifest = take(pg, store, db)
        pg.drop_env(cluster.Env(db, db, "", generation))
    finally:
        _release(pg, db, token)
    return manifest


def _claim(name, generation, token):
    query = (
        "UPDATE environment SET frozen_by = %s WHERE name = %s AND generation = %s AND frozen_by IS NULL RETURNING db"
    )
    if row := ledger.rows(query, token, name, generation):
        return row[0][0]
    raise Conflict("version_conflict" if ledger.environment(name)[1] != generation else "frozen")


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
