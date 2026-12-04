"""Заморозка, дамп и восстановление учебной базы."""

import contextlib
import logging
import os
import secrets
import signal
import subprocess
import time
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
DUMP_TIMEOUT = 60
RESTORE_TIMEOUT = 60
MAX_DUMP = 100 * 1024 * 1024
TERMINATE_WAIT_MS = 1000
FROZEN_SUFFIX = "_frz"

log = logging.getLogger(__name__)


class SnapshotError(Exception):
    pass


class FreezeFailed(SnapshotError):
    pass


class DumpFailed(SnapshotError):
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


def freeze(pg, db, token):
    """После возврата роль не входит, а база переименована: начатый вход её уже не найдёт."""
    claim = "UPDATE environment SET frozen_by = %s WHERE db = %s AND (frozen_by IS NULL OR frozen_by = %s) RETURNING 1"
    if not ledger.rows(claim, token, db, token):
        raise FreezeFailed("environment is busy")
    started = time.monotonic()
    try:
        with control(pg, limit=FREEZE_TIMEOUT) as conn:
            _set_login(conn, db, False)
            crash("mid_freeze")
            _confirm(conn, db, started)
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
                _set_login(conn, db, True)
        lock.execute("UPDATE environment SET frozen_by = NULL WHERE db = %s", [db])


def current_name(pg, db):
    """Имя базы в кластере: у замороженной среды оно отличается."""
    with control(pg) as conn:
        return _current_name(conn, db)


def _current_name(conn, db):
    frozen = db + FROZEN_SUFFIX
    found = conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", [frozen]).fetchone()
    return frozen if found else db


def _confirm(conn, db, started):
    while time.monotonic() - started < FREEZE_TIMEOUT:
        _drain(conn, db, time.monotonic() - started >= DRAIN_TIMEOUT)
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


def _drain(conn, role, force):
    # простаивающие сессии закрываются сразу, выполняющиеся запросы ждут до конца drain
    query = "SELECT pid FROM pg_stat_activity WHERE usename = %s AND (%s OR state IS DISTINCT FROM 'active')"
    for (pid,) in conn.execute(query, [role, force]).fetchall():
        terminate(conn, pid)


def _set_login(conn, role, allowed):
    attr = sql.SQL("LOGIN" if allowed else "NOLOGIN")
    conn.execute(sql.SQL("ALTER ROLE {} {}").format(sql.Identifier(role), attr))


def _rename(conn, old, new):
    conn.execute(sql.SQL("ALTER DATABASE {} RENAME TO {}").format(sql.Identifier(old), sql.Identifier(new)))


def dump(pg, db, path):
    # lock-wait-timeout меньше общего: сервер сам снимет ожидание, даже если клиент уже убит
    wait = f"--lock-wait-timeout={int(DUMP_TIMEOUT * 800)}"
    name = current_name(pg, db)
    with open(path, "wb") as out:
        done = _run(pg, DUMP_TIMEOUT, ["pg_dump", "-Fc", wait, "-d", name], stdout=out)
    if done.returncode:
        raise DumpFailed(_stderr(done))
    if path.stat().st_size > MAX_DUMP:
        raise DumpFailed("dump is too large")


def verify(pg, path):
    """Пробное восстановление: читаемый архив ещё не значит восстановимый."""
    try:
        env = restore(pg, path)
    except RestoreFailed as err:
        raise DumpFailed(f"snapshot is not restorable: {err}") from err
    pg.drop_env(env)


def restore(pg, path, generation=1):
    """Новая база и роль из дампа."""
    name = f"env_{secrets.token_hex(8)}"
    env = cluster.Env(name, name, secrets.token_hex(16), generation)
    ident = sql.Identifier(name)
    try:
        with pg.provisioner() as conn:
            cluster._create_role(conn, env)
            conn.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(ident))
            cluster._revoke_public(conn, name)
            conn.execute(sql.SQL("GRANT CONNECT, TEMPORARY, CREATE ON DATABASE {} TO {}").format(ident, ident))
        # только под самой ролью: код из дампа не может выйти в чужие права
        args = ["pg_restore", "--exit-on-error", "--no-owner", "--no-privileges", "-d", name]
        with open(path, "rb") as src:
            done = _run(pg, RESTORE_TIMEOUT, args, user=name, password=env.password, stdin=src)
        if done.returncode:
            raise RestoreFailed(_stderr(done))
        with pg.provisioner() as conn:
            conn.execute(sql.SQL("REVOKE CREATE ON DATABASE {} FROM {}").format(ident, ident))
        # код из дампа выполнялся под этой ролью и мог сменить ей пароль
        pg.set_password(env)
    except BaseException:
        _discard(pg, env)
        raise
    return env


def _discard(pg, env):
    # ошибка уборки не должна заслонить причину отказа
    try:
        pg.drop_env(env)
    except psycopg.Error:
        log.exception("failed to drop environment: db=%s", env.db)


def _run(pg, timeout, args, user="provisioner", password=None, **kw):
    # timeout внутри контейнера: если убить docker exec снаружи, pg_dump останется работать
    cmd = ["docker", "compose", "-f", str(COMPOSE), "exec", "-T", "-e", "PGPASSWORD", "pg", "timeout", str(timeout)]
    cmd += [args[0], "-h", "127.0.0.1", "-U", user, *args[1:]]
    env = os.environ | {"PGPASSWORD": password or pg._password}
    return subprocess.run(cmd, env=env, stderr=subprocess.PIPE, **kw)


def _stderr(done):
    return done.stderr.decode(errors="replace") or f"exit code {done.returncode}"
