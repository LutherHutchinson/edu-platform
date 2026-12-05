import contextlib
import logging
import os
import secrets
import socket
import threading
import time
from dataclasses import dataclass, field

import psycopg
from psycopg import sql

HOST = "127.0.0.1"
PORT = 55433
CONTROL_PORT = PORT
PLATFORM_DB = "platform_db"
TEMPLATE_DB = "tpl_agro"
CANARY = "canary-platform"
TERMINATE_WAIT_MS = 1000
ROLE_LOCK_TIMEOUT = "3s"
LOCK_GRACE = 1.0
# меньше клиентских дедлайнов: сервер сам снимает ожидание и не копит брошенные backend
LOCK_TIMEOUT = "8s"
CLIENT_STALL = 2.0
WATCH_INTERVAL = 0.2
WATCH_RETRY = 1.0
# только роли сред: платформенные и административные сессии не обрываются
BLOCKERS = (
    "SELECT a.pid, a.usename, a.state FROM unnest(pg_blocking_pids(%s)) b"
    " JOIN pg_stat_activity a ON a.pid = b WHERE a.usename ~ '^env_'"
)
# DROP DATABASE ждёт каждый backend кластера, а застрявший на отдаче результата сам не отвечает
STALLED = (
    "SELECT a.pid, a.usename FROM pg_stat_activity w, pg_stat_activity a WHERE w.pid = %s"
    " AND w.wait_event = 'ProcSignalBarrier' AND a.wait_event = 'ClientWrite' AND a.usename ~ '^env_'"
)
CONTROL_DEADLINE = 3.0
_CTL_PASSWORD = secrets.token_hex(16)
ROLE_SETTINGS = {"work_mem": "4MB", "temp_file_limit": "64MB", "idle_in_transaction_session_timeout": "60s"}


log = logging.getLogger(__name__)


class Spared(Exception):
    """Блокировку держит открытая транзакция роли, которую обрывать нельзя."""


@dataclass
class Env:
    db: str
    role: str
    password: str = field(repr=False)
    generation: int = 1


def connect(db, user, password, host=HOST, port=PORT, **kw):
    kw.setdefault("autocommit", True)
    kw.setdefault("connect_timeout", 5)
    return psycopg.connect(dbname=db, user=user, password=password, host=host, port=port, **kw)


def admin(db="postgres"):
    return connect(db, "postgres", os.environ["POC_PG_PASSWORD"])


def terminate_backend(pid, db):
    """True: завершён, None: своего backend уже нет, False: завершение не подтверждено."""
    # проверка владельца и остановка одним запросом: переиспользованный pid не заденет чужой backend
    query = (
        "SELECT pg_terminate_backend(pid, %s) FROM pg_stat_activity WHERE pid = %s AND datname = %s AND usename = %s"
    )
    # роль среды называется так же, как база
    row = _control(query, [TERMINATE_WAIT_MS, pid, db, db])
    return row[0] if row else None


def backend_alive(pid, db):
    query = "SELECT 1 FROM pg_stat_activity WHERE pid = %s AND datname = %s AND usename = %s"
    return _control(query, [pid, db, db]) is not None


def disconnect(conn):
    """Рвёт сокет, чтобы поток, ждущий ответа, получил ошибку."""
    with contextlib.suppress(psycopg.Error, OSError):
        with socket.socket(fileno=os.dup(conn.fileno())) as sock:
            sock.shutdown(socket.SHUT_RDWR)


def _control(query, params):
    kw = {"port": CONTROL_PORT, "sslmode": "disable", "connect_timeout": 2}
    with connect("postgres", "runner_ctl", _CTL_PASSWORD, **kw) as conn, _deadline(conn, CONTROL_DEADLINE):
        return conn.execute(query, params).fetchone()


@contextlib.contextmanager
def _deadline(conn, seconds):
    # connect_timeout не ограничивает запрос, а statement_timeout не спасает от потерянного ответа
    timer = threading.Timer(seconds, disconnect, [conn])
    timer.start()
    try:
        yield
    finally:
        timer.cancel()
        timer.join()


@contextlib.contextmanager
def unblocking(pg, conn, spare=None, spare_grace=0.0):
    """Ограничивает ожидание блокировок и обрывает студенческие сессии, из-за которых команда стоит."""
    conn.execute(sql.SQL("SET lock_timeout = {}").format(sql.Literal(LOCK_TIMEOUT)))
    done, spared = threading.Event(), threading.Event()
    args = (pg, conn.info.backend_pid, done, spared, spare, spare_grace)
    watcher = threading.Thread(target=_watch_blockers, args=args, daemon=True)
    watcher.start()
    try:
        yield
    except psycopg.Error as err:
        if spared.is_set():
            raise Spared(spare) from err
        raise
    finally:
        done.set()
        watcher.join()


def _watch_blockers(pg, waiter, done, spared, spare, spare_grace):
    if done.wait(LOCK_GRACE):
        return
    held, stalled = {}, {}
    while not done.is_set():
        try:
            with pg.provisioner() as conn:
                while not done.wait(WATCH_INTERVAL):
                    if _end_holders(conn, waiter, held, spare, spare_grace):
                        spared.set()
                        conn.execute("SELECT pg_cancel_backend(%s)", [waiter])
                        return
                    _end_stalled(conn, waiter, stalled)
        except psycopg.Error as err:
            # на ожидание барьера lock_timeout не действует, поэтому наблюдатель не сдаётся
            log.warning("lock watcher failed: waiter=%s err=%r", waiter, err)
            done.wait(WATCH_RETRY)


def _end_holders(conn, waiter, seen, spare, spare_grace):
    """True: блокировку держит открытая транзакция роли spare."""
    for pid, role, state in conn.execute(BLOCKERS, [waiter]).fetchall():
        waited = time.monotonic() - seen.setdefault(pid, time.monotonic())
        if role == spare:
            if (state or "").startswith("idle in transaction"):
                return True
            if waited < spare_grace:
                continue
        elif waited < LOCK_GRACE:
            continue
        _terminate_blocker(conn, pid, role, "holds a lock")
    return False


def _end_stalled(conn, waiter, seen):
    rows = conn.execute(STALLED, [waiter]).fetchall()
    # отсчёт идёт только пока клиент не читает непрерывно
    for pid in seen.keys() - {pid for pid, _ in rows}:
        del seen[pid]
    for pid, role in rows:
        if time.monotonic() - seen.setdefault(pid, time.monotonic()) >= CLIENT_STALL:
            _terminate_blocker(conn, pid, role, "client does not read")


def _terminate_blocker(conn, pid, role, reason):
    log.warning("terminating blocking session: pid=%s role=%s reason=%s", pid, role, reason)
    conn.execute("SELECT pg_terminate_backend(%s, %s)", [pid, TERMINATE_WAIT_MS])


class Cluster:
    def __init__(self):
        self._password = secrets.token_hex(16)

    def provisioner(self, db="postgres"):
        return connect(db, "provisioner", self._password)

    def bootstrap(self):
        with admin() as conn:
            _ensure_role(conn, "provisioner", self._password, "CREATEDB CREATEROLE")
            _ensure_role(conn, "platform_app", secrets.token_hex(16), "")
            # отдельная роль, чтобы runner не получал CREATEDB и CREATEROLE
            _ensure_role(conn, "runner_ctl", _CTL_PASSWORD, "")
            conn.execute("GRANT pg_signal_backend TO runner_ctl")
            conn.execute("GRANT SET ON PARAMETER temp_file_limit TO provisioner")
            if not _db_exists(conn, PLATFORM_DB):
                conn.execute(f"CREATE DATABASE {PLATFORM_DB} OWNER platform_app")
                _seed_platform()
            for db in ("postgres", "template1", PLATFORM_DB):
                _revoke_public(conn, db)
            conn.execute("GRANT CONNECT ON DATABASE postgres TO provisioner, runner_ctl")
        with self.provisioner() as conn:
            if not _db_exists(conn, TEMPLATE_DB):
                conn.execute(f"CREATE DATABASE {TEMPLATE_DB}")
                self._seed_template()
            _revoke_public(conn, TEMPLATE_DB)

    def create_env(self, generation=1):
        name = f"env_{secrets.token_hex(8)}"
        env = Env(db=name, role=name, password=secrets.token_hex(16), generation=generation)
        with self.provisioner() as conn:
            _create_role(conn, env)
            _create_database(conn, env)
        self._hand_over(env)
        return env

    def reset_env(self, old):
        self.drop_env(old)
        return self.create_env(old.generation + 1)

    def drop_env(self, env):
        """Повторный вызов после частичного удаления безопасен."""
        role = sql.Identifier(env.role)
        with self.provisioner() as conn:
            with unblocking(self, conn):
                self._drop_database(conn, env)
            # чужой GRANT на роль не обрывается: без роли можно обойтись, она остаётся без входа
            conn.execute(sql.SQL("SET lock_timeout = {}").format(sql.Literal(ROLE_LOCK_TIMEOUT)))
            conn.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(role))

    def _drop_database(self, conn, env):
        role = sql.Identifier(env.role)
        query = "SELECT rolcanlogin FROM pg_roles WHERE rolname = %s"
        found = conn.execute(query, [env.role]).fetchone()
        # сначала запрет входа, иначе клиент успеет переподключиться до удаления базы
        if found:
            conn.execute(sql.SQL("ALTER ROLE {} NOLOGIN").format(role))
        try:
            conn.execute("SELECT pg_terminate_backend(pid, 1000) FROM pg_stat_activity WHERE usename = %s", [env.role])
            # без FORCE: autovacuum сервер останавливает сам, а FORCE требует на это прав
            conn.execute(sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(env.db)))
        except psycopg.Error:
            if found == (True,):
                conn.execute(sql.SQL("ALTER ROLE {} LOGIN").format(role))
            raise

    def set_password(self, env):
        with self.provisioner() as conn:
            query = sql.SQL("ALTER ROLE {} PASSWORD {}")
            conn.execute(query.format(sql.Identifier(env.role), sql.Literal(env.password)))

    def _hand_over(self, env):
        role = sql.Identifier(env.role)
        with self.provisioner(env.db) as conn:
            conn.execute(sql.SQL("ALTER SCHEMA agro OWNER TO {}").format(role))
            for table in ("field", "sensor", "reading", "canary"):
                conn.execute(sql.SQL("ALTER TABLE agro.{} OWNER TO {}").format(sql.Identifier(table), role))
            conn.execute("INSERT INTO agro.canary VALUES (%s)", [f"canary-{env.db}"])

    def _seed_template(self):
        with self.provisioner(TEMPLATE_DB) as conn:
            conn.execute("CREATE SCHEMA agro")
            conn.execute("CREATE TABLE agro.field (id int PRIMARY KEY, name text NOT NULL, area numeric(8,2))")
            conn.execute("CREATE TABLE agro.sensor (id int PRIMARY KEY, field_id int REFERENCES agro.field)")
            conn.execute("CREATE TABLE agro.reading (sensor_id int REFERENCES agro.sensor, at timestamptz, value real)")
            conn.execute("CREATE TABLE agro.canary (value text)")
            conn.execute("SELECT setseed(0.42)")
            conn.execute(
                "INSERT INTO agro.field SELECT i, 'field ' || i, round((random() * 500)::numeric, 2)"
                " FROM generate_series(1, 20) i"
            )
            conn.execute("INSERT INTO agro.sensor SELECT i, 1 + i % 20 FROM generate_series(1, 100) i")
            conn.execute(
                "INSERT INTO agro.reading SELECT 1 + i % 100, timestamptz '2026-01-01' + i * interval '1 hour',"
                " random() * 40 FROM generate_series(1, 10000) i"
            )


def _create_role(conn, env):
    role = sql.Identifier(env.role)
    query = sql.SQL("CREATE ROLE {} LOGIN CONNECTION LIMIT 3 PASSWORD {}")
    conn.execute(query.format(role, sql.Literal(env.password)))
    conn.execute(sql.SQL("GRANT {} TO provisioner WITH INHERIT TRUE, SET TRUE").format(role))
    for name, value in ROLE_SETTINGS.items():
        conn.execute(sql.SQL("ALTER ROLE {} SET {} = {}").format(role, sql.Identifier(name), sql.Literal(value)))


def _create_database(conn, env):
    db = sql.Identifier(env.db)
    # база закрыта для входа, пока у PUBLIC не отозваны права
    query = sql.SQL("CREATE DATABASE {} TEMPLATE {} ALLOW_CONNECTIONS false")
    conn.execute(query.format(db, sql.Identifier(TEMPLATE_DB)))
    _revoke_public(conn, env.db)
    conn.execute(sql.SQL("GRANT CONNECT, TEMPORARY ON DATABASE {} TO {}").format(db, sql.Identifier(env.role)))
    conn.execute(sql.SQL("ALTER DATABASE {} ALLOW_CONNECTIONS true").format(db))


def _revoke_public(conn, db):
    conn.execute(sql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(sql.Identifier(db)))


def _ensure_role(conn, name, password, attrs):
    exists = conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", [name]).fetchone()
    verb = "ALTER" if exists else "CREATE"
    query = sql.SQL("{} ROLE {} LOGIN {} PASSWORD {}")
    conn.execute(query.format(sql.SQL(verb), sql.Identifier(name), sql.SQL(attrs), sql.Literal(password)))


def _db_exists(conn, name):
    return conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", [name]).fetchone() is not None


def _seed_platform():
    with admin(PLATFORM_DB) as conn:
        conn.execute("CREATE TABLE canary (value text)")
        conn.execute("INSERT INTO canary VALUES (%s)", [CANARY])
