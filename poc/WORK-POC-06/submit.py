"""Шаги отправки, сброса и архивации среды."""

import contextlib
import logging
import uuid

import cluster
import ledger
import psycopg
import snapshot

MAX_TRIES = 3
UNREFERENCED = (
    "NOT EXISTS (SELECT 1 FROM submission s WHERE s.snapshot = c.name)"
    " AND NOT EXISTS (SELECT 1 FROM environment e WHERE e.archive = c.name)"
    " AND NOT EXISTS (SELECT 1 FROM operation o WHERE o.snapshot = c.name)"
)
GARBAGE = f"SELECT c.name, c.creator FROM db_copy c WHERE (NOT c.ready OR c.kind = 'snapshot') AND {UNREFERENCED}"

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
            "INSERT INTO operation (id, attempt, key, generation, engine_version, status)"
            " VALUES (%s, %s, %s, %s, %s, 'running')",
            [op, attempt, key, generation, ledger.ENGINE_VERSION],
        )
        conn.execute("UPDATE attempt SET status = 'submitting' WHERE id = %s", [attempt])
        return op


def run(pg, op):
    """Шаги worker после accept, повторная доставка вызывает снова."""
    with _exclusive(op):
        worker = uuid.uuid4()
        ledger.rows("UPDATE operation SET worker = %s, tries = tries + 1 WHERE id = %s", worker, op)
        attempt, status, generation, snap, tries, name = ledger.rows(
            "SELECT o.attempt, o.status, o.generation, o.snapshot, o.tries, a.environment FROM operation o"
            " JOIN attempt a ON a.id = o.attempt WHERE o.id = %s",
            op,
        )[0]
        db, current = ledger.environment(name)
        if status == "running":
            try:
                if tries > MAX_TRIES:
                    raise Conflict("deliveries exhausted")
                if current != generation:
                    raise Conflict("generation")
                snapshot.freeze(pg, db, op, keep_transactions=True)
                snapshot.crash("after_freeze")
                if snap is None:
                    snap = take(pg, db)
                    _record(op, worker, snap)
                commit(op, snap, worker)
                snapshot.crash("after_commit")
            except Conflict as err:
                log.warning("submission failed: operation=%s err=%r", op, err)
                fail(op, worker)
            except snapshot.SnapshotError as err:
                if isinstance(err, snapshot.QueueBusy) and tries < MAX_TRIES:
                    raise
                log.warning("submission failed: operation=%s err=%r", op, err)
                fail(op, worker)
            except Exception:
                # до исчерпания доставок среда остаётся замороженной и снимок переиспользуется
                if tries < MAX_TRIES:
                    raise
                log.exception("submission failed after retries: operation=%s", op)
                fail(op, worker)
        status = ledger.rows("SELECT status FROM operation WHERE id = %s", op)[0][0]
        if status != "running":
            _thaw(pg, db, op)
        return status


def take(pg, db):
    return snapshot.take(pg, db)


def commit(op, snap, worker=None):
    with ledger.app(autocommit=False) as conn:
        query = (
            "SELECT attempt, key, generation, engine_version, status, worker FROM operation WHERE id = %s FOR UPDATE"
        )
        attempt, key, generation, version, status, owner = conn.execute(query, [op]).fetchone()
        if status != "running" or worker not in (None, owner):
            raise Conflict("operation")
        query = (
            "SELECT e.db, e.generation, e.frozen_by FROM environment e JOIN attempt a ON a.environment = e.name"
            " WHERE a.id = %s FOR UPDATE OF e"
        )
        db, current, frozen_by = conn.execute(query, [attempt]).fetchone()
        if current != generation:
            raise Conflict("generation")
        if frozen_by != op:
            raise Conflict("freeze")
        query = "SELECT 1 FROM db_copy WHERE name = %s AND kind = 'snapshot' AND source = %s AND ready"
        if not conn.execute(query, [snap, db]).fetchone():
            raise Conflict("snapshot")
        conn.execute(
            "INSERT INTO submission VALUES (%s, %s, %s, %s, %s, %s)",
            [attempt, key, op, generation, version, snap],
        )
        conn.execute("INSERT INTO artifact VALUES (%s, 'db_snapshot', %s)", [attempt, snap])
        conn.execute("INSERT INTO outbox (kind, attempt) VALUES ('SubmissionAccepted', %s)", [attempt])
        conn.execute("UPDATE attempt SET status = 'submitted' WHERE id = %s", [attempt])
        conn.execute("UPDATE operation SET status = 'succeeded' WHERE id = %s", [op])


def fail(op, worker=None):
    with ledger.app(autocommit=False) as conn:
        query = (
            "UPDATE operation SET status = 'failed', snapshot = NULL WHERE id = %s AND status = 'running'"
            " AND (%s::uuid IS NULL OR worker = %s) RETURNING attempt"
        )
        if row := conn.execute(query, [op, worker, worker]).fetchone():
            conn.execute("UPDATE attempt SET status = 'in_progress' WHERE id = %s", [row[0]])
    snapshot.crash("after_fail")


def _record(op, worker, snap):
    query = "UPDATE operation SET snapshot = %s WHERE id = %s AND worker = %s AND status = 'running' RETURNING 1"
    if not ledger.rows(query, snap, op, worker):
        raise Conflict("superseded")


@contextlib.contextmanager
def _exclusive(token):
    # после гибели worker блокировка снимается сама
    with ledger.try_lock(token) as taken:
        if not taken:
            raise Conflict("operation is running")
        yield


def _thaw(pg, db, token):
    try:
        snapshot.unfreeze(pg, db, token)
    except psycopg.Error as err:
        # исход уже записан, unfreeze повторит следующая доставка или recover
        log.warning("unfreeze failed: db=%s token=%s err=%r", db, token, err)


def recover(pg):
    """Снимает заморозки, за которыми не стоит ни живой процесс, ни незавершённая операция."""
    _fail_exhausted(pg)
    for db, token in ledger.rows("SELECT db, frozen_by FROM environment WHERE frozen_by IS NOT NULL"):
        with ledger.try_lock(token) as free:
            if free and not ledger.rows("SELECT 1 FROM operation WHERE id = %s AND status = 'running'", token):
                _thaw(pg, db, token)


def _fail_exhausted(pg):
    # очередь могла прекратить доставки ровно на последней, тогда отказ записать больше некому
    query = (
        "SELECT o.id, a.environment FROM operation o JOIN attempt a ON a.id = o.attempt"
        " WHERE o.status = 'running' AND o.tries >= %s"
    )
    for op, name in ledger.rows(query, MAX_TRIES):
        with ledger.try_lock(op) as free:
            if free:
                log.warning("submission failed: operation=%s err=deliveries exhausted", op)
                fail(op)
                _thaw(pg, ledger.environment(name)[0], op)


def cleanup(pg):
    """Удаляет недостроенные копии и снимки без ссылок, чей создатель уже не работает."""
    for name, creator in ledger.rows(GARBAGE):
        with ledger.try_lock(creator) as free:
            if not free or not ledger.rows(f"{GARBAGE} AND c.name = %s", name):
                continue
            try:
                snapshot.discard(pg, name)
            except (psycopg.Error, snapshot.SnapshotError) as err:
                log.warning("cleanup failed: db=%s err=%r", name, err)


def check_copy(pg, attempt):
    return snapshot.restore(pg, ledger.submissions(attempt)[0][2])


def reset(pg, name, expected_generation):
    token = uuid.uuid4()
    with _exclusive(token):
        db = _claim(name, expected_generation, token)
        try:
            last = ledger.rows(
                "SELECT s.snapshot FROM submission s JOIN attempt a ON a.id = s.attempt"
                " JOIN outbox o ON o.attempt = s.attempt WHERE a.environment = %s ORDER BY o.id DESC LIMIT 1",
                name,
            )
            if last:
                env = snapshot.restore(pg, last[0][0], expected_generation + 1)
            else:
                env = pg.create_env(expected_generation + 1)
            try:
                with _fenced(name, token) as conn:
                    _replace(pg, cluster.Env(db, db, "", expected_generation), env)
                    _move(conn, name, env)
            except Conflict:
                pg.drop_env(env)
                raise
        finally:
            ledger.rows("UPDATE environment SET frozen_by = NULL WHERE name = %s AND frozen_by = %s", name, token)
    return env


def _replace(pg, old, new):
    try:
        _drop(pg, old)
    except psycopg.Error:
        pg.drop_env(new)
        raise


def _drop(pg, env):
    """Отказ удалить роль после удаления базы не отменяет операцию."""
    try:
        pg.drop_env(env)
    except psycopg.Error as err:
        if snapshot.exists(pg, env.db):
            raise
        log.warning("role is left: role=%s err=%r", env.role, err)


def archive(pg, name):
    """Снимок среды серии, затем удаление базы."""
    db, generation = ledger.environment(name)
    token = uuid.uuid4()
    with _exclusive(token):
        try:
            snapshot.freeze(pg, db, token)
            snapshot.crash("after_freeze")
            snap = take(pg, db)
            # ссылка фиксируется до удаления базы и переживает гибель процесса
            ledger.rows("UPDATE environment SET archive = %s WHERE name = %s AND frozen_by = %s", snap, name, token)
            with _fenced(name, token):
                # удаляется под замороженным именем: возврат имени открыл бы вход, уже прошедший проверку LOGIN
                _drop(pg, cluster.Env(snapshot.current_name(pg, db), db, "", generation))
                snapshot.crash("after_drop")
        finally:
            _thaw(pg, db, token)
    return snap


@contextlib.contextmanager
def _fenced(name, token):
    """Держит claim среды на время необратимого шага: unfreeze ждёт ту же строку."""
    with ledger.app(autocommit=False) as conn:
        query = "SELECT 1 FROM environment WHERE name = %s AND frozen_by = %s FOR UPDATE"
        if not conn.execute(query, [name, token]).fetchone():
            raise Conflict("superseded")
        yield conn


def _claim(name, generation, token):
    query = (
        "UPDATE environment SET frozen_by = %s WHERE name = %s AND generation = %s AND frozen_by IS NULL RETURNING db"
    )
    if row := ledger.rows(query, token, name, generation):
        return row[0][0]
    raise Conflict("version_conflict" if ledger.environment(name)[1] != generation else "frozen")


def reopen(pg, name, snap):
    _, generation = ledger.environment(name)
    env = snapshot.restore(pg, snap, generation + 1)
    with ledger.app() as conn:
        _move(conn, name, env)
    return env


def _move(conn, name, env):
    conn.execute("UPDATE environment SET db = %s, generation = %s WHERE name = %s", [env.db, env.generation, name])


def _open_transaction(pg, db):
    query = "SELECT 1 FROM pg_stat_activity WHERE usename = %s AND state LIKE 'idle in transaction%%'"
    with snapshot.control(pg) as conn:
        return conn.execute(query, [db]).fetchone() is not None
