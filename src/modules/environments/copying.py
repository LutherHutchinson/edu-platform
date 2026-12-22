import logging
import re
import time
from contextlib import contextmanager, suppress

import psycopg
from django.conf import settings
from django.db import DatabaseError, connections
from psycopg import sql

from modules.environments.checksums import digest

NAME = re.compile(r"(env|snap)_[0-9a-f]{16}")
FROZEN_SUFFIX = "_frz"
READY = "environment ready"

# схема и были ли у владельца USAGE и CREATE на неё
# public принадлежит pg_database_owner, копия под него не попадает, поэтому право новой роли выдаётся на время
OWN_SCHEMAS = (
    "SELECT nspname, has.usage, has.make FROM pg_namespace n, LATERAL (SELECT"
    " coalesce(bool_or(a.privilege_type = 'USAGE'), false) AS usage,"
    " coalesce(bool_or(a.privilege_type = 'CREATE'), false) AS make"
    " FROM aclexplode(coalesce(n.nspacl, acldefault('n', n.nspowner))) a"
    " WHERE a.grantee = n.nspowner AND n.nspowner <> 'pg_database_owner'::regrole) has"
    " WHERE nspname NOT LIKE 'pg\\_%%' AND nspname <> 'information_schema'"
    " AND pg_get_userbyid(nspowner) IN (%s, 'pg_database_owner')"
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
# такие таблицы очищаются после аварии сервера, а SET LOGGED перестроил бы индексы кодом студента
UNLOGGED = (
    "SELECT format('%I.%I', n.nspname, c.relname) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
    " WHERE c.relpersistence = 'u' AND c.relkind IN ('r', 'S', 'm', 'p') ORDER BY 1 LIMIT 5"
)
DEFAULT_KINDS = {"r": "TABLES", "S": "SEQUENCES", "f": "FUNCTIONS", "T": "TYPES", "n": "SCHEMAS", "L": "LARGE OBJECTS"}

log = logging.getLogger(__name__)


class CopyRefused(Exception):
    """База не подходит для копии: слишком большая, много объектов или есть UNLOGGED."""


class SnapshotMissing(Exception):
    pass


class CopyTimeout(Exception):
    """Очередь передачи владения не освободилась или сама передача не уложилась в срок."""


class QueueBusy(CopyTimeout):
    pass


class TransferTimeout(CopyTimeout):
    pass


def check_name(name):
    if not NAME.fullmatch(name):
        raise ValueError("environment name is invalid")


class SnapshotCopier:
    """Снимки и восстановление баз копированием; код студента при этом не выполняется."""

    def take(self, source, snap):
        """Копия замороженной базы под ролью-держателем без входа; возвращает размер в байтах."""
        check_name(source)
        check_name(snap)
        try:
            return self._take(source, snap)
        except BaseException:
            self._discard(snap)
            raise

    def restore(self, snap, name):
        """Идемпотентно: недостроенная база с этим именем сносится, отметка готовности ставится последней."""
        check_name(snap)
        check_name(name)
        with self.control() as conn:
            if not self._database_exists(conn, snap):
                raise SnapshotMissing("snapshot is not available")
        self.drop(name)
        try:
            self._restore(snap, name)
        except BaseException:
            self._discard(name)
            raise

    def checksum(self, snap):
        """Сумма структуры и данных снимка; ChecksumTimeout, если подсчёт не уложился в checksum_s."""
        check_name(snap)
        limit = settings.SNAPSHOTS["checksum_s"]
        with self.control() as conn:
            self._allow(conn, snap, True)
        try:
            with self.control(snap, limit=limit) as conn:
                return digest(conn, limit)
        finally:
            with self.control() as conn:
                self._allow(conn, snap, False)

    def _take(self, source, snap):
        limits = settings.SNAPSHOTS
        with self.control() as conn:
            src = self._current_name(conn, source)
            size = conn.execute("SELECT pg_database_size(%s)", [src]).fetchone()[0]
            if size > limits["max_size"]:
                raise CopyRefused(f"database is too large: {size} bytes")
            self._create_holder(conn, snap)
            self._copy(conn, src, snap)
        try:
            self._refuse_oversized(snap)
            self._reassign(snap, source, snap)
        finally:
            # REASSIGN OWNED забирает и саму исходную базу, а она должна остаться за студентом
            self._return_database(src, source)
        self._refuse_unlogged(snap)
        with self.control() as conn:
            self._grant(conn, src, source)
            self._allow(conn, snap, False)
        return size

    def _restore(self, snap, name):
        with self.control() as conn:
            self._create_role(conn, name)
            self._copy(conn, snap, name)
        self._reassign(name, snap, name)
        # база среды принадлежит её роли, как у созданной из шаблона
        self._return_database(name, name)
        with self.control() as conn:
            self._grant(conn, name, name)
            conn.execute(sql.SQL("COMMENT ON ROLE {} IS {}").format(sql.Identifier(name), sql.Literal(READY)))

    def _discard(self, name):
        # ошибка уборки не должна заслонить причину отказа, остаток заберёт cleanup
        try:
            self.drop(name)
        except (psycopg.Error, ValueError):
            log.exception("failed to drop copy: db=%s", name)

    def _return_database(self, db, role):
        with self.control() as conn:
            conn.execute(sql.SQL("ALTER DATABASE {} OWNER TO {}").format(sql.Identifier(db), sql.Identifier(role)))

    def _current_name(self, conn, name):
        frozen = name + FROZEN_SUFFIX
        return frozen if self._database_exists(conn, frozen) else name

    def _create_holder(self, conn, name):
        role = sql.Identifier(name)
        conn.execute(sql.SQL("CREATE ROLE {} NOLOGIN").format(role))
        conn.execute(sql.SQL("GRANT {} TO CURRENT_USER WITH INHERIT TRUE, SET TRUE").format(role))

    def _copy(self, conn, source, target):
        ms = max(1, int(settings.SNAPSHOTS["copy_s"] * 1000))
        conn.execute(sql.SQL("SET statement_timeout = {}").format(sql.Literal(ms)))
        query = sql.SQL("CREATE DATABASE {} TEMPLATE {} ALLOW_CONNECTIONS false")
        conn.execute(query.format(sql.Identifier(target), sql.Identifier(source)))
        conn.execute("RESET statement_timeout")
        conn.execute(sql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(sql.Identifier(target)))

    @contextmanager
    def _slot(self):
        """Ограничивает число одновременных передач владения во всех процессах; слот держит сессия платформы."""
        limits = settings.SNAPSHOTS
        deadline = time.monotonic() + limits["queue_s"]
        query = "SELECT pg_try_advisory_lock(hashtext(%s))"
        conn = connections["default"].copy()
        try:
            with conn.cursor() as cur:
                while not self._try_slots(cur, query, limits["slots"]):
                    if time.monotonic() > deadline:
                        raise QueueBusy("ownership transfer queue timeout")
                    time.sleep(0.05)
                yield
        finally:
            # соединение пула переживает close вместе с сессионной блокировкой; на оборванном её уже нет
            with suppress(DatabaseError), conn.cursor() as cur:
                cur.execute("SELECT pg_advisory_unlock_all()")
            conn.close()

    def _try_slots(self, cur, query, slots):
        for i in range(slots):
            cur.execute(query, [f"reassign:{i}"])
            if cur.fetchone()[0]:
                return True
        return False

    def _reassign(self, db, old, new):
        """Передаёт объекты и права копии новому владельцу, код из базы при этом не выполняется."""
        ident, was, to = sql.Identifier(db), sql.Identifier(old), sql.Identifier(new)
        with self.control() as conn:
            self._allow(conn, db, True)
        # время передачи ограничено: число политик и их ширина не должны занимать очередь надолго
        limit = settings.SNAPSHOTS["transfer_s"]
        started = time.monotonic()

        def step():
            if time.monotonic() - started > limit:
                raise TransferTimeout("ownership transfer is too slow")

        with self._slot(), self.control(db, limit=limit) as conn:
            schemas = conn.execute(OWN_SCHEMAS, [old]).fetchall()
            # без CREATE на базе и USAGE, CREATE на схемах новый владелец не может принять объекты и политики
            conn.execute(sql.SQL("GRANT CREATE ON DATABASE {} TO {}").format(ident, to))
            for schema, _, _ in schemas:
                conn.execute(sql.SQL("GRANT USAGE, CREATE ON SCHEMA {} TO {}").format(sql.Identifier(schema), to))
            conn.execute(sql.SQL("REASSIGN OWNED BY {} TO {}").format(was, to))
            step()
            # REASSIGN не переносит политики и права по умолчанию, а DROP OWNED их удаляет
            self._move_policies(conn, old, new, step)
            self._copy_default_acl(conn, old, new, step)
            # отзывает и права на общих объектах, в том числе CONNECT на исходную базу
            conn.execute(sql.SQL("DROP OWNED BY {}").format(was))
            for schema, usage, create in schemas:
                for privilege, had in (("USAGE", usage), ("CREATE", create)):
                    if not had:
                        query = sql.SQL("REVOKE {} ON SCHEMA {} FROM {}")
                        conn.execute(query.format(sql.SQL(privilege), sql.Identifier(schema), to))
            conn.execute(sql.SQL("REVOKE CREATE ON DATABASE {} FROM {}").format(ident, to))
            step()

    def _refuse_oversized(self, db):
        with self.control() as conn:
            self._allow(conn, db, True)
        with self.control(db) as conn:
            count = conn.execute(OBJECTS).fetchone()[0]
        if count > settings.SNAPSHOTS["max_objects"]:
            raise CopyRefused(f"too many objects: {count}")

    def _refuse_unlogged(self, db):
        with self.control(db) as conn:
            if found := conn.execute(UNLOGGED).fetchall():
                raise CopyRefused("unlogged relations: " + ", ".join(row[0] for row in found))

    def _move_policies(self, conn, old, new, step):
        for name, schema, table, roles in conn.execute(OWN_POLICIES, [old]).fetchall():
            targets = sql.SQL(", ").join(sql.Identifier(new if role == old else role) for role in roles)
            query = sql.SQL("ALTER POLICY {} ON {} TO {}")
            conn.execute(query.format(sql.Identifier(name), sql.Identifier(schema, table), targets))
            step()

    def _copy_default_acl(self, conn, old, new, step):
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
            step()

    def _grant(self, conn, db, role):
        query = sql.SQL("GRANT CONNECT, TEMPORARY ON DATABASE {} TO {}")
        conn.execute(query.format(sql.Identifier(db), sql.Identifier(role)))

    def _allow(self, conn, db, allowed):
        query = sql.SQL("ALTER DATABASE {} ALLOW_CONNECTIONS {}")
        conn.execute(query.format(sql.Identifier(db), sql.SQL("true" if allowed else "false")))
