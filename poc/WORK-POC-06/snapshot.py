"""Заморозка учебной базы, снимок и восстановление копированием."""

import contextlib
import logging
import os
import secrets
import signal
import time
import uuid
from pathlib import Path

import cluster
import ledger
import psycopg
from psycopg import sql

COMPOSE = Path(__file__).parent / "compose.yaml"
PORT = cluster.PORT
CONNECT_TIMEOUT = 2
CONTROL_LIMIT = 10.0
DRAIN_TIMEOUT = 6.0
FREEZE_TIMEOUT = 15.0
COPY_TIMEOUT = 60.0
MAX_SIZE = 100 * 1024 * 1024
TERMINATE_WAIT_MS = 1000
FROZEN_SUFFIX = "_frz"

log = logging.getLogger(__name__)


class SnapshotError(Exception):
    pass


class FreezeFailed(SnapshotError):
    pass


class SessionOpen(FreezeFailed):
    pass


class CopyFailed(SnapshotError):
    pass


class RestoreFailed(SnapshotError):
    pass


def crash(point):
    if os.environ.get("POC_CRASH") == point:
        os.kill(os.getpid(), signal.SIGKILL)


@contextlib.contextmanager
def control(pg, db="postgres", limit=None):
    limit = limit or CONTROL_LIMIT
    kw = {"port": PORT, "sslmode": "disable", "connect_timeout": CONNECT_TIMEOUT}
    with cluster.connect(db, "provisioner", pg._password, **kw) as conn, cluster._deadline(conn, limit):
        yield conn


def backends(conn, role):
    return [row[0] for row in conn.execute("SELECT pid FROM pg_stat_activity WHERE usename = %s", [role])]


def terminate(conn, pid):
    conn.execute("SELECT pg_terminate_backend(%s, %s)", [pid, TERMINATE_WAIT_MS])


def freeze(pg, db, token, keep_transactions=False):
    """После возврата роль не входит, а база переименована: начатый вход её уже не найдёт."""
    claim = "UPDATE environment SET frozen_by = %s WHERE db = %s AND (frozen_by IS NULL OR frozen_by = %s) RETURNING 1"
    if not ledger.rows(claim, token, db, token):
        raise FreezeFailed("environment is busy")
    started = time.monotonic()
    try:
        with control(pg, limit=FREEZE_TIMEOUT) as conn:
            _set_login(conn, db, False)
            crash("mid_freeze")
            _confirm(conn, db, started, keep_transactions)
    except psycopg.Error as err:
        raise FreezeFailed(str(err)) from err


def unfreeze(pg, db, token):
    """Снимает только свою заморозку, повторный вызов безопасен."""
    with ledger.app(autocommit=False) as lock:
        held = "SELECT 1 FROM environment WHERE db = %s AND frozen_by = %s FOR UPDATE"
        if not lock.execute(held, [db, token]).fetchone():
            return
        with control(pg) as conn:
            if _current_name(conn, db) != db:
                _rename(conn, db + FROZEN_SUFFIX, db)
            if conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", [db]).fetchone():
                # права на базу могли пропасть, если копирование оборвалось после DROP OWNED
                if cluster._db_exists(conn, db):
                    _grant(conn, db, db)
                _set_login(conn, db, True)
        lock.execute("UPDATE environment SET frozen_by = NULL WHERE db = %s", [db])


def current_name(pg, db):
    """Имя базы в кластере: у замороженной среды оно отличается."""
    with control(pg) as conn:
        return _current_name(conn, db)


def exists(pg, db):
    with control(pg) as conn:
        return cluster._db_exists(conn, db)


def _current_name(conn, db):
    frozen = db + FROZEN_SUFFIX
    found = conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", [frozen]).fetchone()
    return frozen if found else db


def _confirm(conn, db, started, keep_transactions):
    while time.monotonic() - started < FREEZE_TIMEOUT:
        _drain(conn, db, time.monotonic() - started >= DRAIN_TIMEOUT, keep_transactions)
        if backends(conn, db):
            time.sleep(0.05)
            continue
        if _current_name(conn, db) != db:
            return
        # переименование отказывает, пока к базе идёт вход, ещё не видимый по роли
        try:
            _rename(conn, db, db + FROZEN_SUFFIX)
        except psycopg.errors.ObjectInUse:
            continue
        crash("mid_rename")
    raise FreezeFailed("backends are not confirmed gone")


def _drain(conn, role, force, keep_transactions):
    # простаивающие сессии закрываются сразу, выполняющиеся запросы ждут до конца drain
    query = "SELECT pid, state FROM pg_stat_activity WHERE usename = %s"
    sessions = conn.execute(query, [role]).fetchall()
    # обрыв молча потерял бы незакоммиченную работу, поэтому отказ и сессия остаётся жить
    # состояния берутся тем же запросом, иначе транзакция успеет появиться между проверкой и обрывом
    if keep_transactions and any((state or "").startswith("idle in transaction") for _, state in sessions):
        raise SessionOpen("session_open")
    for pid, state in sessions:
        if force or state != "active":
            terminate(conn, pid)


def _set_login(conn, role, allowed):
    attr = sql.SQL("LOGIN" if allowed else "NOLOGIN")
    conn.execute(sql.SQL("ALTER ROLE {} {}").format(sql.Identifier(role), attr))


def _rename(conn, old, new):
    conn.execute(sql.SQL("ALTER DATABASE {} RENAME TO {}").format(sql.Identifier(old), sql.Identifier(new)))


def take(pg, db):
    """Копия базы под ролью-держателем без входа, возвращает имя снимка."""
    name = f"snap_{secrets.token_hex(8)}"
    with _tracked(pg, name, "snapshot", db):
        try:
            with pg.provisioner() as conn:
                source = _current_name(conn, db)
                size = conn.execute("SELECT pg_database_size(%s)", [source]).fetchone()[0]
                if size > MAX_SIZE:
                    raise CopyFailed(f"database is too large: {size} bytes")
                _create_holder(conn, name)
                _copy(conn, source, name)
            crash("after_clone")
            _reassign(pg, name, db, name)
            with pg.provisioner() as conn:
                _grant(conn, source, db)
                _allow(conn, name, False)
        except psycopg.Error as err:
            raise CopyFailed(str(err)) from err
        crash("before_ready")
        ledger.rows("UPDATE db_copy SET ready = true WHERE name = %s", name)
    crash("after_copy")
    return name


def restore(pg, snap, generation=1):
    """Новая база и роль из снимка."""
    name = f"env_{secrets.token_hex(8)}"
    env = cluster.Env(name, name, secrets.token_hex(16), generation)
    with _tracked(pg, name, "environment", None):
        if not ledger.rows("SELECT 1 FROM db_copy WHERE name = %s AND kind = 'snapshot' AND ready", snap):
            raise RestoreFailed(f"snapshot is not available: {snap}")
        try:
            with pg.provisioner() as conn:
                cluster._create_role(conn, env)
                _copy(conn, snap, name)
            _reassign(pg, name, snap, name)
            with pg.provisioner() as conn:
                _grant(conn, name, name)
        except psycopg.Error as err:
            raise RestoreFailed(str(err)) from err
        # выданная копия живёт своей жизнью, учитывается только недостроенная
        ledger.rows("DELETE FROM db_copy WHERE name = %s", name)
    return env


def discard(pg, name):
    """Удаляет копию, на которую никто не ссылается."""
    try:
        with ledger.app(autocommit=False) as conn:
            # удаление строки первым: внешний ключ не даст убрать нужный снимок
            conn.execute("DELETE FROM db_copy WHERE name = %s", [name])
            pg.drop_env(cluster.Env(name, name, ""))
    except psycopg.errors.ForeignKeyViolation as err:
        raise SnapshotError(f"snapshot is referenced: {name}") from err


@contextlib.contextmanager
def _tracked(pg, name, kind, source):
    """Учитывает копию до создания, чтобы после гибели процесса её можно было найти."""
    held = ledger.rows("SELECT frozen_by FROM environment WHERE db = %s AND frozen_by IS NOT NULL", source)
    token = held[0][0] if held else uuid.uuid4()
    # блокировку токена заморозки уже держит вызывающий
    with contextlib.nullcontext() if held else ledger.try_lock(token):
        ledger.rows(
            "INSERT INTO db_copy (name, kind, source, creator) VALUES (%s, %s, %s, %s)", name, kind, source, token
        )
        try:
            yield
        except BaseException:
            _discard(pg, name)
            raise


def _discard(pg, name):
    # ошибка уборки не должна заслонить причину отказа, остаток заберёт cleanup
    try:
        discard(pg, name)
    except psycopg.Error:
        log.exception("failed to drop copy: db=%s", name)


def _create_holder(conn, name):
    role = sql.Identifier(name)
    conn.execute(sql.SQL("CREATE ROLE {} NOLOGIN").format(role))
    conn.execute(sql.SQL("GRANT {} TO provisioner WITH INHERIT TRUE, SET TRUE").format(role))


def _copy(conn, source, target):
    ms = max(1, int(COPY_TIMEOUT * 1000))
    conn.execute(sql.SQL("SET statement_timeout = {}").format(sql.Literal(ms)))
    query = sql.SQL("CREATE DATABASE {} TEMPLATE {} ALLOW_CONNECTIONS false")
    with cluster._deadline(conn, COPY_TIMEOUT + CONTROL_LIMIT):
        conn.execute(query.format(sql.Identifier(target), sql.Identifier(source)))
    conn.execute("RESET statement_timeout")
    cluster._revoke_public(conn, target)


def _reassign(pg, db, old, new):
    """Передаёт объекты копии новому владельцу, код из базы при этом не выполняется."""
    ident, was, to = sql.Identifier(db), sql.Identifier(old), sql.Identifier(new)
    schemas = (
        "SELECT nspname FROM pg_namespace WHERE nspname NOT LIKE 'pg\\_%%' AND nspname <> 'information_schema'"
        " AND pg_get_userbyid(nspowner) = %s"
    )
    with pg.provisioner() as conn:
        _allow(conn, db, True)
    with pg.provisioner(db) as conn:
        # без CREATE на базе и схемах новый владелец не может принять объекты
        conn.execute(sql.SQL("GRANT CREATE ON DATABASE {} TO {}").format(ident, to))
        for (schema,) in conn.execute(schemas, [old]).fetchall():
            conn.execute(sql.SQL("GRANT CREATE ON SCHEMA {} TO {}").format(sql.Identifier(schema), to))
        conn.execute(sql.SQL("REASSIGN OWNED BY {} TO {}").format(was, to))
        crash("mid_reassign")
        # отзывает и права на общих объектах, в том числе CONNECT на исходную базу
        conn.execute(sql.SQL("DROP OWNED BY {}").format(was))
        conn.execute(sql.SQL("REVOKE CREATE ON DATABASE {} FROM {}").format(ident, to))


def _grant(conn, db, role):
    query = sql.SQL("GRANT CONNECT, TEMPORARY ON DATABASE {} TO {}")
    conn.execute(query.format(sql.Identifier(db), sql.Identifier(role)))


def _allow(conn, db, allowed):
    query = sql.SQL("ALTER DATABASE {} ALLOW_CONNECTIONS {}")
    conn.execute(query.format(sql.Identifier(db), sql.SQL("true" if allowed else "false")))
