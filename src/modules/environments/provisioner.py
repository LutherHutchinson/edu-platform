import hashlib
import hmac
import time
from contextlib import contextmanager

import psycopg
from django.conf import settings
from psycopg import sql

from modules.environments.blockers import unblocking
from modules.environments.contracts import CHECK, POSTGRESQL, SQLITE
from modules.environments.copying import FROZEN_SUFFIX, READY, SnapshotCopier, check_name
from modules.environments.sqlite_provisioner import SqliteCluster

# ограничения роли среды: заглушка для расчётов и временных файлов одного студента
ROLE_SETTINGS = {"work_mem": "4MB", "temp_file_limit": "64MB", "idle_in_transaction_session_timeout": "60s"}
CONNECTION_LIMIT = 3
STATEMENT_TIMEOUT_MS = 120_000
DROP_TRIES = 5
DROP_PAUSE = 0.3
TERMINATE_WAIT_MS = 1000
OPEN_TRANSACTION_MS = 500
POLL_PAUSE = 0.05
# больше подсказки не нужны, а чужая схема не должна раздувать страницу
CATALOG_COLUMNS = 2000


def role_password(name):
    """Пароль роли среды считается из имени и ключа: в БД платформы его нет."""
    _check(name)
    return hmac.new(settings.LEARNING_ROLE_KEY.encode(), f"role:{name}".encode(), hashlib.sha256).hexdigest()


class TransactionOpen(Exception):
    pass


class FreezeFailed(Exception):
    pass


class PostgresProvisioner(SnapshotCopier):
    """Создаёт и удаляет базы и роли сред в своём кластере; имя роли совпадает с именем базы."""

    def __init__(self, cluster="LEARNING_DB"):
        self._cluster = cluster

    def create(self, name, init_script):
        """Идемпотентно: недостроенное и прежнее содержимое сносится, отметка готовности ставится последней."""
        _check(name)
        self.drop(name)
        with self.control() as conn:
            self._create_role(conn, name)
            self._create_database(conn, name)
        # скрипт идёт отдельным подключением самой роли среды: прав provisioner у него нет
        with self.control(name, user=name, password=role_password(name)) as conn:
            try:
                conn.execute(init_script)
            except psycopg.Error as err:
                # проверка шаблона отличает ошибку скрипта от сбоя кластера
                err.from_script = True
                raise
        with self.control() as conn:
            conn.execute(sql.SQL("COMMENT ON ROLE {} IS {}").format(sql.Identifier(name), sql.Literal(READY)))

    def catalog(self, name):
        """{таблица: [столбцы]} из того, что видно самой роли среды; вне схемы public имя идёт со схемой."""
        _check(name)
        with self.control(name, user=name, password=role_password(name)) as conn:
            # в восстановленной базе студент мог завести свои операторы в search_path
            conn.execute("SET search_path TO pg_catalog")
            rows = conn.execute(
                "SELECT table_schema, table_name, column_name FROM information_schema.columns"
                " WHERE table_schema NOT IN ('pg_catalog', 'information_schema')"
                " ORDER BY table_schema, table_name, ordinal_position LIMIT %s",
                [CATALOG_COLUMNS],
            ).fetchall()
        tables = {}
        for schema, table, column in rows:
            tables.setdefault(table if schema == "public" else f"{schema}.{table}", []).append(column)
        return tables

    def drop(self, name):
        _check(name)
        role = sql.Identifier(name)
        with self.control() as conn:
            if conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", [name]).fetchone():
                # сначала запрет входа, иначе клиент успеет переподключиться до удаления базы
                conn.execute(sql.SQL("ALTER ROLE {} NOLOGIN").format(role))
                conn.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE usename = %s", [name])
            self._drop_database(conn, name)
            self._return_databases(conn, name)
            conn.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(role))

    def _return_databases(self, conn, name):
        """База среды, оставшаяся за держателем снимка после прерванной передачи, возвращается её роли."""
        query = "SELECT datname FROM pg_database WHERE datdba = (SELECT oid FROM pg_roles WHERE rolname = %s)"
        for (db,) in conn.execute(query, [name]).fetchall():
            owner = db.removesuffix(FROZEN_SUFFIX)
            if db != name and conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", [owner]).fetchone():
                conn.execute(sql.SQL("ALTER DATABASE {} OWNER TO {}").format(sql.Identifier(db), sql.Identifier(owner)))

    def snapshot_leftovers(self):
        """Имена баз и ролей снимков, которые ещё есть в кластере."""
        query = (
            "SELECT datname FROM pg_database WHERE datname ~ '^snap_' "
            "UNION SELECT rolname FROM pg_roles WHERE rolname ~ '^snap_'"
        )
        with self.control() as conn:
            return {row[0] for row in conn.execute(query).fetchall()}

    def size(self, name):
        with self.control() as conn:
            return conn.execute("SELECT pg_database_size(%s)", [name]).fetchone()[0]

    def terminate(self, name):
        """Обрывает все сессии роли среды."""
        _check(name)
        with self.control() as conn:
            conn.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE usename = %s", [name])

    def exists(self, name):
        _check(name)
        with self.control() as conn:
            return conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", [name]).fetchone() is not None

    def ready(self, name):
        """Построена до конца: отметка на роли (её студент менять не может) ставится последним шагом."""
        _check(name)
        with self.control() as conn:
            row = conn.execute(
                "SELECT shobj_description(r.oid, 'pg_authid') FROM pg_roles r "
                "JOIN pg_database d ON d.datname = r.rolname WHERE r.rolname = %s",
                [name],
            ).fetchone()
        return bool(row and row[0] == READY)

    def freeze(self, name):
        """После возврата роль не входит, сессий нет, а база переименована: начатый вход её уже не найдёт."""
        _check(name)
        limits = settings.SNAPSHOTS
        started = time.monotonic()
        with self.control(limit=limits["freeze_s"]) as conn:
            self._set_login(conn, name, False)
            self._confirm_empty(conn, name, started, limits)

    def open_transaction(self, name):
        _check(name)
        query = "SELECT 1 FROM pg_stat_activity WHERE usename = %s AND state LIKE 'idle in transaction%%'"
        with self.control() as conn:
            return conn.execute(query, [name]).fetchone() is not None

    def has_source_access(self, name):
        _check(name)
        with self.control() as conn:
            current = self._current_name(conn, name)
            # join вместо has_database_privilege(имя): без роли среды запрос даёт пустой ответ, а не ошибку
            row = conn.execute(
                "SELECT has_database_privilege(r.oid, d.oid, 'CONNECT') FROM pg_database d "
                "JOIN pg_roles r ON r.rolname = %s WHERE d.datname = %s AND d.datdba = r.oid",
                [name, current],
            ).fetchone()
            return bool(row and row[0])

    def unfreeze(self, name):
        """Возвращает имя и вход; повторный вызов безопасен."""
        _check(name)
        with self.control() as conn:
            if self._database_exists(conn, name + FROZEN_SUFFIX) and not self._database_exists(conn, name):
                self._rename(conn, name + FROZEN_SUFFIX, name)
            if self._database_exists(conn, name):
                # DROP OWNED при копировании мог отозвать права на исходную БД; список как при создании в copying
                ident = sql.Identifier(name)
                conn.execute(sql.SQL("GRANT CONNECT, TEMPORARY ON DATABASE {} TO {}").format(ident, ident))
                self._set_login(conn, name, True)

    def _confirm_empty(self, conn, name, started, limits):
        while time.monotonic() - started < limits["freeze_s"]:
            force = time.monotonic() - started >= limits["drain_s"]
            self._drain(conn, name, force)
            if self._backends(conn, name):
                time.sleep(POLL_PAUSE)
                continue
            if self._database_exists(conn, name + FROZEN_SUFFIX):
                return
            # переименование отказывает, пока к базе идёт вход, ещё не видимый по роли
            try:
                self._rename(conn, name, name + FROZEN_SUFFIX)
            except psycopg.errors.ObjectInUse:
                time.sleep(POLL_PAUSE)
                continue
        raise FreezeFailed("backends are not confirmed gone")

    def _drain(self, conn, name, force):
        # простаивающие сессии закрываются сразу, выполняющиеся запросы ждут до конца drain
        query = (
            "SELECT pid, state, clock_timestamp() - state_change > %s * interval '1 millisecond' "
            "FROM pg_stat_activity WHERE usename = %s"
        )
        for pid, state, settled in conn.execute(query, [OPEN_TRANSACTION_MS, name]).fetchall():
            # незавершённую транзакцию платформа не откатывает; между командами одного запроса простой короче
            if not force and (state or "").startswith("idle in transaction"):
                if settled:
                    raise TransactionOpen("the environment has an open transaction")
                continue
            if force or state != "active":
                conn.execute("SELECT pg_terminate_backend(%s, %s)", [pid, TERMINATE_WAIT_MS])

    def _backends(self, conn, name):
        return conn.execute("SELECT 1 FROM pg_stat_activity WHERE usename = %s", [name]).fetchall()

    def _set_login(self, conn, name, allowed):
        attr = sql.SQL("LOGIN" if allowed else "NOLOGIN")
        conn.execute(sql.SQL("ALTER ROLE {} {}").format(sql.Identifier(name), attr))

    def _rename(self, conn, old, new):
        conn.execute(sql.SQL("ALTER DATABASE {} RENAME TO {}").format(sql.Identifier(old), sql.Identifier(new)))

    def _database_exists(self, conn, name):
        return conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", [name]).fetchone() is not None

    @contextmanager
    def control(self, db="postgres", user=None, password=None, limit=None, unblock=None):
        cfg = getattr(settings, self._cluster)
        timeout_ms = int((limit or 0) * 1000) or STATEMENT_TIMEOUT_MS
        with psycopg.connect(
            dbname=db,
            user=user or cfg["USER"],
            password=password or cfg["PASSWORD"],
            options=f"-c statement_timeout={timeout_ms}",
            host=cfg["HOST"],
            port=cfg["PORT"],
            connect_timeout=5,
            autocommit=True,
        ) as conn:
            # подключение самой роли среды (скрипт шаблона) команд кластера не выполняет
            if (user is None) if unblock is None else unblock:
                with unblocking(self, conn):
                    yield conn
            else:
                yield conn

    def _drop_database(self, conn, name):
        query = sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name))
        for attempt in range(DROP_TRIES):
            try:
                conn.execute(query)
                return
            except psycopg.errors.WrongObjectType:
                # роль среды может пометить свою базу как template, тогда она не удаляется
                conn.execute(sql.SQL("ALTER DATABASE {} IS_TEMPLATE false").format(sql.Identifier(name)))
            except (psycopg.errors.InsufficientPrivilege, psycopg.errors.ObjectInUse):
                # FORCE не может остановить служебный процесс (например autovacuum), на следующей попытке его уже нет
                if attempt == DROP_TRIES - 1:
                    raise
                time.sleep(DROP_PAUSE)

    def _create_role(self, conn, name):
        role = sql.Identifier(name)
        query = sql.SQL("CREATE ROLE {} LOGIN CONNECTION LIMIT {} PASSWORD {}")
        conn.execute(query.format(role, sql.Literal(CONNECTION_LIMIT), sql.Literal(role_password(name))))
        conn.execute(sql.SQL("GRANT {} TO CURRENT_USER WITH INHERIT TRUE, SET TRUE").format(role))
        for key, value in ROLE_SETTINGS.items():
            conn.execute(sql.SQL("ALTER ROLE {} SET {} = {}").format(role, sql.Identifier(key), sql.Literal(value)))

    def _create_database(self, conn, name):
        db = sql.Identifier(name)
        conn.execute(sql.SQL("CREATE DATABASE {} OWNER {}").format(db, db))
        conn.execute(sql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(db))


_check = check_name

provisioner = PostgresProvisioner()
check_provisioner = PostgresProvisioner("CHECK_DB")


def for_kind(kind, engine=POSTGRESQL, number=None):
    """Кластер, в котором живут среды этого вида и движка; SQLite привязывается к номеру поколения."""
    if engine == POSTGRESQL:
        return check_provisioner if kind == CHECK else provisioner
    if engine == SQLITE and kind != CHECK:
        if not isinstance(number, int) or number < 1:
            raise ValueError("sqlite cluster needs a generation number")
        return SqliteCluster(
            settings.SQLITE_RUNNER_URL,
            settings.SQLITE_RUNNER_CAPABILITY_KEY.encode(),
            number,
            settings.LEARNING_DB_QUOTA,
        )
    raise ValueError("engine is not available for this environment")
