import hashlib
import time

import psycopg
from psycopg import sql

# порядок строк и столбцы, которые меняют служебные процессы и смена владельца, а не правка снимка
CATALOGS = {
    "pg_namespace": ("oid", ["nspowner", "nspacl"]),
    "pg_class": (
        "oid",
        [
            "relowner", "relacl", "relfilenode", "relpages", "reltuples", "relallvisible", "relallfrozen",
            "relfrozenxid", "relminmxid", "relhasindex", "relhasrules", "relhastriggers", "relhassubclass",
        ],
    ),
    "pg_attribute": ("attrelid, attnum", ["attacl"]),
    "pg_attrdef": ("oid", []),
    "pg_constraint": ("oid", []),
    "pg_index": ("indexrelid", ["indcheckxmin"]),
    "pg_inherits": ("inhrelid, inhseqno", []),
    "pg_rewrite": ("oid", []),
    "pg_trigger": ("oid", []),
    "pg_policy": ("oid", ["polroles"]),
    "pg_proc": ("oid", ["proowner", "proacl"]),
    "pg_aggregate": ("aggfnoid", []),
    "pg_type": ("oid", ["typowner", "typacl"]),
    "pg_enum": ("oid", []),
    "pg_range": ("rngtypid", []),
    "pg_cast": ("oid", []),
    "pg_operator": ("oid", ["oprowner"]),
    "pg_opclass": ("oid", ["opcowner"]),
    "pg_collation": ("oid", ["collowner"]),
    "pg_statistic_ext": ("oid", ["stxowner"]),
    "pg_sequence": ("seqrelid", []),
    "pg_description": ("objoid, classoid, objsubid", []),
}  # fmt: skip
CATALOG_COLUMNS = (
    "SELECT attname FROM pg_attribute WHERE attrelid = %s::regclass AND attnum > 0 AND NOT attisdropped"
    " AND attname <> ALL(%s) ORDER BY attnum"
)
RELATIONS = (
    "SELECT c.oid, n.nspname, c.relname, c.relkind::text, c.relforcerowsecurity,"
    " has_schema_privilege(n.oid, 'USAGE'), has_table_privilege(c.oid, 'SELECT'),"
    " c.reltoastrelid <> 0 AND pg_relation_size(c.reltoastrelid) > %s"
    " FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
    " WHERE c.oid >= 16384 AND c.relkind IN ('r', 'm', 'S') AND c.relpersistence <> 't' AND c.relispopulated"
    " ORDER BY c.oid"
)
# столбцы без сжатия и с двоичным видом: у aclitem его нет
PLAIN_COLUMNS = (
    "SELECT a.attname FROM pg_attribute a JOIN pg_type t ON t.oid = a.atttypid WHERE a.attrelid = %s"
    " AND a.attnum > 0 AND NOT a.attisdropped AND a.attgenerated = '' AND a.attstorage = 'p' AND t.typsend <> 0"
    " ORDER BY a.attnum"
)
LARGE_OBJECTS = (
    "SELECT oid, has_largeobject_privilege(oid, 'SELECT') FROM pg_largeobject_metadata ORDER BY oid"
)  # fmt: skip
LARGE_OBJECT_PART = 1024 * 1024
# строка COPY приходит в память целиком, а сжатое значение распаковывается до 255 раз
TOAST_LIMIT = 512 * 1024


class ChecksumTimeout(Exception):
    pass


def digest(conn, limit):
    """SHA-256 структуры и данных базы под ролью платформы; база не меняется.

    Данные таблиц читает только прямой COPY: SELECT и to_jsonb выполнили бы функции студента
    из индексов и приведений типов.
    """
    deadline = time.monotonic() + limit

    def step():
        if time.monotonic() > deadline:
            raise ChecksumTimeout("checksum is too slow")

    conn.execute("SET search_path TO pg_catalog")
    # с off политика студента даёт ошибку, а не выполняется
    conn.execute("SET row_security TO off")
    # иначе чтение большой таблицы начинается с произвольного места
    conn.execute("SET synchronize_seqscans TO off")
    total = hashlib.sha256()
    try:
        with conn.transaction(force_rollback=True):
            for name, (keys, skip) in CATALOGS.items():
                total.update(_catalog(conn, name, keys, skip, step))
            for oid, *relation in conn.execute(RELATIONS, [TOAST_LIMIT]).fetchall():
                total.update(b"%d" % oid + _relation(conn, oid, *relation, step))
            for oid, readable in conn.execute(LARGE_OBJECTS).fetchall():
                total.update(b"%d" % oid + _large_object(conn, oid, readable, step))
    except psycopg.errors.QueryCanceled as err:
        raise ChecksumTimeout("checksum is too slow") from err
    return total.hexdigest()


def _catalog(conn, name, keys, skip, step):
    columns = [sql.Identifier(row[0]) for row in conn.execute(CATALOG_COLUMNS, [name, skip]).fetchall()]
    query = sql.SQL("(SELECT {} FROM {} WHERE {}::oid >= 16384 ORDER BY {})").format(
        sql.SQL(", ").join(columns), sql.Identifier(name), sql.SQL(keys.split(",")[0]), sql.SQL(keys)
    )
    return _copy(conn, query, step)


def _relation(conn, oid, schema, name, kind, forced, usage, select, wide, step):
    table = sql.Identifier(schema, name)
    # студент мог закрыть таблицу и от владельца; права действуют до отката транзакции
    if not usage:
        conn.execute(sql.SQL("GRANT USAGE ON SCHEMA {} TO CURRENT_USER").format(sql.Identifier(schema)))
    if not select:
        conn.execute(sql.SQL("GRANT SELECT ON {} TO CURRENT_USER").format(table))
    if forced:
        conn.execute(sql.SQL("ALTER TABLE {} NO FORCE ROW LEVEL SECURITY").format(table))
    if kind == "S":
        return _copy(conn, sql.SQL("(SELECT * FROM {})").format(table), step)
    if wide:
        return _plain(conn, oid, table, step)
    try:
        with conn.transaction():
            return _copy(conn, table, step)
    except psycopg.errors.UndefinedFunction:
        return _plain(conn, oid, table, step)


def _plain(conn, oid, table, step):
    """Только столбцы постоянной длины; остальное в этой таблице сумма не проверяет."""
    columns = [sql.Identifier(row[0]) for row in conn.execute(PLAIN_COLUMNS, [oid]).fetchall()]
    if not columns:
        return b"no plain columns"
    return _copy(conn, sql.SQL("{} ({})").format(table, sql.SQL(", ").join(columns)), step)


def _large_object(conn, oid, readable, step):
    if not readable:
        conn.execute(sql.SQL("GRANT SELECT ON LARGE OBJECT {} TO CURRENT_USER").format(sql.Literal(oid)))
    out = hashlib.sha256()
    offset = 0
    while part := conn.execute("SELECT lo_get(%s, %s, %s)", [oid, offset, LARGE_OBJECT_PART]).fetchone()[0]:
        step()
        out.update(part)
        offset += len(part)
    return out.digest()


def _copy(conn, source, step):
    out = hashlib.sha256()
    step()
    with conn.cursor().copy(sql.SQL("COPY {} TO STDOUT (FORMAT binary)").format(source)) as copy:
        for chunk in copy:
            step()
            out.update(chunk)
    return out.digest()
