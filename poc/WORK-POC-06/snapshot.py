"""Наивная версия для RED: read-only вместо заморозки, restore под provisioner."""

import os
import secrets
import signal
import subprocess
from pathlib import Path

import cluster
from psycopg import sql

COMPOSE = Path(__file__).parent / "compose.yaml"
PORT = cluster.PORT
DRAIN_TIMEOUT = 6.0
FREEZE_TIMEOUT = 15.0
DUMP_TIMEOUT = 60
RESTORE_TIMEOUT = 60
MAX_DUMP = 100 * 1024 * 1024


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


def control(pg, db="postgres"):
    return cluster.connect(db, "provisioner", pg._password, port=PORT, sslmode="disable")


def backends(conn, role):
    return [row[0] for row in conn.execute("SELECT pid FROM pg_stat_activity WHERE usename = %s", [role])]


def terminate(conn, pid):
    conn.execute("SELECT pg_terminate_backend(%s, 1000)", [pid])


def freeze(pg, db, token):
    with control(pg) as conn:
        conn.execute(sql.SQL("ALTER ROLE {} SET default_transaction_read_only = on").format(sql.Identifier(db)))
        crash("mid_freeze")


def unfreeze(pg, db, token):
    with control(pg) as conn:
        conn.execute(sql.SQL("ALTER ROLE {} RESET default_transaction_read_only").format(sql.Identifier(db)))


def dump(pg, db, path):
    with open(path, "wb") as out:
        _run(pg, DUMP_TIMEOUT, ["pg_dump", "-Fc", "-d", db], stdout=out)


def restore(pg, path, generation=1):
    """Новая база и роль из дампа."""
    name = f"env_{secrets.token_hex(8)}"
    env = cluster.Env(name, name, secrets.token_hex(16), generation)
    ident = sql.Identifier(name)
    with pg.provisioner() as conn:
        cluster._create_role(conn, env)
        conn.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(ident))
        cluster._revoke_public(conn, name)
        conn.execute(sql.SQL("GRANT CONNECT, TEMPORARY, CREATE ON DATABASE {} TO {}").format(ident, ident))
    args = ["pg_restore", "--exit-on-error", "--no-owner", f"--role={name}", "-d", name]
    with open(path, "rb") as src:
        done = _run(pg, RESTORE_TIMEOUT, args, stdin=src)
    if done.returncode:
        raise RestoreFailed(done.stderr.decode(errors="replace"))
    with pg.provisioner() as conn:
        conn.execute(sql.SQL("REVOKE CREATE ON DATABASE {} FROM {}").format(ident, ident))
    return env


def _run(pg, timeout, args, **kw):
    # timeout внутри контейнера: если убить docker exec снаружи, pg_dump останется работать
    cmd = ["docker", "compose", "-f", str(COMPOSE), "exec", "-T", "-e", "PGPASSWORD", "pg", "timeout", str(timeout)]
    cmd += [args[0], "-h", "127.0.0.1", "-U", "provisioner", *args[1:]]
    env = os.environ | {"PGPASSWORD": pg._password}
    return subprocess.run(cmd, env=env, stderr=subprocess.PIPE, **kw)
