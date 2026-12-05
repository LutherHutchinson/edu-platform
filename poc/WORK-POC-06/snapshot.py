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
# передача владения берёт блокировку на каждый объект, а таблица блокировок общая на весь кластер
MAX_OBJECTS = 2000
REASSIGN_SLOTS = 2
QUEUE_TIMEOUT = 60.0
TERMINATE_WAIT_MS = 1000
FROZEN_SUFFIX = "_frz"

# схема и были ли у владельца USAGE и CREATE на неё
OWN_SCHEMAS = (
    "SELECT nspname, has.usage, has.make FROM pg_namespace n, LATERAL (SELECT"
    " coalesce(bool_or(a.privilege_type = 'USAGE'), false) AS usage,"
    " coalesce(bool_or(a.privilege_type = 'CREATE'), false) AS make"
    " FROM aclexplode(coalesce(n.nspacl, acldefault('n', n.nspowner))) a WHERE a.grantee = n.nspowner) has"
    " WHERE nspname NOT LIKE 'pg\\_%%' AND nspname <> 'information_schema' AND pg_get_userbyid(nspowner) = %s"
)
OWN_POLICIES = (
    "SELECT p.polname, n.nspname, c.relname, ARRAY(SELECT pg_get_userbyid(r) FROM unnest(p.polroles) r)"
    " FROM pg_policy p JOIN pg_class c ON c.oid = p.polrelid JOIN pg_namespace n ON n.oid = c.relnamespace"
    " WHERE (SELECT oid FROM pg_roles WHERE rolname = %s) = ANY (p.polroles)"
)
# общие права по умолчанию заменяют встроенные, права в схеме только добавляются к ним
OWN_DEFAULTS = """
WITH d AS (
    SELECT defaclnamespace AS ns, defaclobjtype AS kind, defaclacl AS acl, defaclrole AS owner
    FROM pg_default_acl WHERE defaclrole = (SELECT oid FROM pg_roles WHERE rolname = %s)),
actual AS (
    SELECT d.ns, d.kind, a.grantee, a.privilege_type, a.is_grantable FROM d, aclexplode(d.acl) a),
builtin AS (
    SELECT d.ns, d.kind, a.grantee, a.privilege_type, a.is_grantable
    FROM d, aclexplode(acldefault(CASE d.kind WHEN 'S' THEN 's' ELSE d.kind END, d.owner)) a WHERE d.ns = 0),
changes AS (
    SELECT 'REVOKE' AS verb, * FROM (TABLE builtin EXCEPT TABLE actual) r
    UNION ALL SELECT 'GRANT', * FROM (TABLE actual EXCEPT TABLE builtin) g)
SELECT verb, n.nspname, kind::text, CASE WHEN grantee <> 0 THEN pg_get_userbyid(grantee) END,
    privilege_type, is_grantable
FROM changes LEFT JOIN pg_namespace n ON n.oid = ns
ORDER BY verb DESC
"""
# объекты после initdb: отношения с индексами и toast, политики и всё остальное с владельцем, кроме large objects
OBJECTS = (
    "SELECT (SELECT count(*) FROM pg_class WHERE oid >= 16384) + (SELECT count(*) FROM pg_policy)"
    " + (SELECT count(*) FROM pg_shdepend"
    " WHERE dbid = (SELECT oid FROM pg_database WHERE datname = current_database()) AND deptype = 'o'"
    " AND classid NOT IN ('pg_class'::regclass, 'pg_largeobject'::regclass))"
)
DEFAULT_KINDS = {"r": "TABLES", "S": "SEQUENCES", "f": "FUNCTIONS", "T": "TYPES", "n": "SCHEMAS", "L": "LARGE OBJECTS"}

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


class QueueBusy(SnapshotError):
    """Очередь передач занята: операцию стоит повторить, а не отклонять."""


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
        spare = db if keep_transactions else None
        with control(pg, limit=FREEZE_TIMEOUT) as conn, cluster.unblocking(pg, conn, spare, DRAIN_TIMEOUT):
            _set_login(conn, db, False)
            crash("mid_freeze")
            _confirm(conn, db, started, keep_transactions)
    except cluster.Spared as err:
        raise SessionOpen("session_open") from err
    except psycopg.Error as err:
        raise FreezeFailed(str(err)) from err


def unfreeze(pg, db, token):
    """Снимает только свою заморозку, повторный вызов безопасен."""
    with ledger.app(autocommit=False) as lock:
        held = "SELECT 1 FROM environment WHERE db = %s AND frozen_by = %s FOR UPDATE"
        if not lock.execute(held, [db, token]).fetchone():
            return
        with control(pg) as conn, cluster.unblocking(pg, conn):
            if _current_name(conn, db) != db:
                _rename(conn, db + FROZEN_SUFFIX, db)
            _reopen_login(conn, db)
        lock.execute("UPDATE environment SET frozen_by = NULL WHERE db = %s", [db])


def _reopen_login(conn, db):
    # роль без базы остаётся закрытой: на неё могли сослаться права в чужом снимке
    if not cluster._db_exists(conn, db):
        return
    query = (
        "SELECT rolcanlogin, has_database_privilege(oid, %s, 'CONNECT')"
        " AND has_database_privilege(oid, %s, 'TEMPORARY') FROM pg_roles WHERE rolname = %s"
    )
    if row := conn.execute(query, [db, db, db]).fetchone():
        can_login, granted = row
        # лишняя команда ждала бы чужую транзакцию, поэтому меняется только недостающее
        # права пропадают, если копирование оборвалось после DROP OWNED
        if not granted:
            _grant(conn, db, db)
        if not can_login:
            _set_login(conn, db, True)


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
            with pg.provisioner() as conn, cluster.unblocking(pg, conn):
                source = _current_name(conn, db)
                size = conn.execute("SELECT pg_database_size(%s)", [source]).fetchone()[0]
                if size > MAX_SIZE:
                    raise CopyFailed(f"database is too large: {size} bytes")
                _create_holder(conn, name)
                _copy(conn, source, name)
            crash("after_clone")
            _refuse_oversized(pg, name)
            _reassign(pg, name, db, name)
            _refuse_unlogged(pg, name)
            with pg.provisioner() as conn, cluster.unblocking(pg, conn):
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
            with pg.provisioner() as conn, cluster.unblocking(pg, conn):
                cluster._create_role(conn, env)
                _copy(conn, snap, name)
            _reassign(pg, name, snap, name)
            with pg.provisioner() as conn, cluster.unblocking(pg, conn):
                _grant(conn, name, name)
        except (psycopg.Error, CopyFailed) as err:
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
            _stop_copy(pg, name)
            pg.drop_env(cluster.Env(name, name, ""))
    except psycopg.errors.ForeignKeyViolation as err:
        raise SnapshotError(f"snapshot is referenced: {name}") from err


def _stop_copy(pg, name):
    """Дожидается конца копирования, пережившего своего клиента: иначе база появится уже после удаления."""
    query = "SELECT pid FROM pg_stat_activity WHERE application_name = %s AND pid <> pg_backend_pid()"
    with control(pg) as conn:
        for pid in [row[0] for row in conn.execute(query, [name]).fetchall()]:
            terminate(conn, pid)
        if conn.execute(query, [name]).fetchone():
            raise SnapshotError(f"copy is still running: {name}")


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
    except (psycopg.Error, SnapshotError):
        log.exception("failed to drop copy: db=%s", name)


def _create_holder(conn, name):
    role = sql.Identifier(name)
    conn.execute(sql.SQL("CREATE ROLE {} NOLOGIN").format(role))
    conn.execute(sql.SQL("GRANT {} TO provisioner WITH INHERIT TRUE, SET TRUE").format(role))


def _copy(conn, source, target):
    ms = max(1, int(COPY_TIMEOUT * 1000))
    conn.execute(sql.SQL("SET statement_timeout = {}").format(sql.Literal(ms)))
    # по имени копии discard находит копирование, оставшееся без клиента
    conn.execute(sql.SQL("SET application_name = {}").format(sql.Literal(target)))
    query = sql.SQL("CREATE DATABASE {} TEMPLATE {} ALLOW_CONNECTIONS false")
    with cluster._deadline(conn, COPY_TIMEOUT + CONTROL_LIMIT):
        conn.execute(query.format(sql.Identifier(target), sql.Identifier(source)))
    conn.execute("RESET statement_timeout")
    cluster._revoke_public(conn, target)


def _reassign(pg, db, old, new):
    """Передаёт объекты и права копии новому владельцу, код из базы при этом не выполняется."""
    ident, was, to = sql.Identifier(db), sql.Identifier(old), sql.Identifier(new)
    with pg.provisioner() as conn, cluster.unblocking(pg, conn):
        _allow(conn, db, True)
    with _slot(), pg.provisioner(db) as conn, cluster.unblocking(pg, conn):
        schemas = conn.execute(OWN_SCHEMAS, [old]).fetchall()
        # без CREATE на базе и USAGE, CREATE на схемах новый владелец не может принять объекты и политики
        conn.execute(sql.SQL("GRANT CREATE ON DATABASE {} TO {}").format(ident, to))
        for schema, _, _ in schemas:
            conn.execute(sql.SQL("GRANT USAGE, CREATE ON SCHEMA {} TO {}").format(sql.Identifier(schema), to))
        conn.execute(sql.SQL("REASSIGN OWNED BY {} TO {}").format(was, to))
        crash("mid_reassign")
        # REASSIGN не переносит политики и права по умолчанию, а DROP OWNED их удаляет
        _move_policies(conn, old, new)
        _copy_default_acl(conn, old, new)
        # отзывает и права на общих объектах, в том числе CONNECT на исходную базу
        conn.execute(sql.SQL("DROP OWNED BY {}").format(was))
        for schema, usage, create in schemas:
            for privilege, had in (("USAGE", usage), ("CREATE", create)):
                if not had:
                    query = sql.SQL("REVOKE {} ON SCHEMA {} FROM {}")
                    conn.execute(query.format(sql.SQL(privilege), sql.Identifier(schema), to))
        conn.execute(sql.SQL("REVOKE CREATE ON DATABASE {} FROM {}").format(ident, to))


@contextlib.contextmanager
def _slot():
    """Ограничивает число одновременных передач владения во всех процессах."""
    deadline = time.monotonic() + QUEUE_TIMEOUT
    query = "SELECT pg_try_advisory_lock(hashtext(%s))"
    with ledger.app() as conn:
        while not any(conn.execute(query, [f"reassign:{i}"]).fetchone()[0] for i in range(REASSIGN_SLOTS)):
            if time.monotonic() > deadline:
                raise QueueBusy("ownership transfer queue timeout")
            time.sleep(0.05)
        yield


def _refuse_oversized(pg, db):
    with pg.provisioner() as conn:
        _allow(conn, db, True)
    with pg.provisioner(db) as conn:
        count = conn.execute(OBJECTS).fetchone()[0]
    if count > MAX_OBJECTS:
        raise CopyFailed(f"too many objects: {count}")


def _move_policies(conn, old, new):
    for name, schema, table, roles in conn.execute(OWN_POLICIES, [old]).fetchall():
        targets = sql.SQL(", ").join(sql.Identifier(new if role == old else role) for role in roles)
        query = sql.SQL("ALTER POLICY {} ON {} TO {}")
        conn.execute(query.format(sql.Identifier(name), sql.Identifier(schema, table), targets))


def _copy_default_acl(conn, old, new):
    for verb, schema, kind, grantee, privilege, grantable in conn.execute(OWN_DEFAULTS, [old]).fetchall():
        target = sql.SQL("PUBLIC") if grantee is None else sql.Identifier(new if grantee == old else grantee)
        scope = sql.SQL("IN SCHEMA {}").format(sql.Identifier(schema)) if schema else sql.SQL("")
        query = sql.SQL("ALTER DEFAULT PRIVILEGES FOR ROLE {} {} {} {} ON {} {} {}{}")
        conn.execute(
            query.format(
                sql.Identifier(new),
                scope,
                sql.SQL(verb),
                sql.SQL(privilege),
                sql.SQL(DEFAULT_KINDS[kind]),
                sql.SQL("TO" if verb == "GRANT" else "FROM"),
                target,
                sql.SQL(" WITH GRANT OPTION" if grantable and verb == "GRANT" else ""),
            )
        )


def _refuse_unlogged(pg, db):
    # такие таблицы очищаются после аварии сервера, а SET LOGGED перестроил бы индексы кодом студента
    query = (
        "SELECT format('%I.%I', n.nspname, c.relname) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
        " WHERE c.relpersistence = 'u' AND c.relkind IN ('r', 'S', 'm', 'p') ORDER BY 1 LIMIT 5"
    )
    with pg.provisioner(db) as conn:
        if found := conn.execute(query).fetchall():
            raise CopyFailed("unlogged relations: " + ", ".join(row[0] for row in found))


def _grant(conn, db, role):
    query = sql.SQL("GRANT CONNECT, TEMPORARY ON DATABASE {} TO {}")
    conn.execute(query.format(sql.Identifier(db), sql.Identifier(role)))


def _allow(conn, db, allowed):
    query = sql.SQL("ALTER DATABASE {} ALLOW_CONNECTIONS {}")
    conn.execute(query.format(sql.Identifier(db), sql.SQL("true" if allowed else "false")))
