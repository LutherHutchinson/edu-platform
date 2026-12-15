"""Различия SQLite и PostgreSQL на учебных запросах: скрипт на оба движка, результат даёт последний запрос"""

import sqlite3

INS = "INSERT INTO t VALUES ('b'), ('A'), ('a'), ('B')"
PG_TEMP_TABLE = "SELECT count(*) FROM pg_class WHERE relname = 't' AND relpersistence = 't'"

# (что проверяет, скрипт SQLite, скрипт PostgreSQL или None, если тот же)
CASES = [
    (
        "S1 внешний ключ по умолчанию",
        [
            "CREATE TABLE p (id INTEGER PRIMARY KEY)",
            "CREATE TABLE c (p INTEGER REFERENCES p(id))",
            "INSERT INTO c VALUES (99)",
            "SELECT count(*) FROM c",
        ],
        [
            "CREATE TEMP TABLE p (id INTEGER PRIMARY KEY)",
            "CREATE TEMP TABLE c (p INTEGER REFERENCES p(id))",
            "INSERT INTO c VALUES (99)",
            "SELECT count(*) FROM c",
        ],
    ),
    (
        "S2 строка в INTEGER",
        ["CREATE TABLE t (x INTEGER)", "INSERT INTO t VALUES ('abc')", "SELECT x, typeof(x) FROM t"],
        ["CREATE TEMP TABLE t (x INTEGER)", "INSERT INTO t VALUES ('abc')", "SELECT x FROM t"],
    ),
    ("S3 NOT IN с NULL", ["SELECT 1 WHERE 1 NOT IN (2, NULL)"], None),
    ("S4 целочисленное деление", ["SELECT 7 / 2"], None),
    ("S4 деление на ноль", ["SELECT 1 / 0"], None),
    ("S5 LIKE и регистр", ["SELECT 'ABC' LIKE 'abc'"], None),
    (
        "S5 сортировка",
        ["CREATE TABLE t (x)", INS, "SELECT group_concat(x, ',') FROM (SELECT x FROM t ORDER BY x)"],
        ["CREATE TEMP TABLE t (x text)", INS, "SELECT string_agg(x, ',') FROM (SELECT x FROM t ORDER BY x) s"],
    ),
    (
        "S6 столбец вне GROUP BY",
        ["CREATE TABLE t (g, v)", "INSERT INTO t VALUES (1, 'a'), (1, 'b')", "SELECT g, v FROM t GROUP BY g"],
        [
            "CREATE TEMP TABLE t (g int, v text)",
            "INSERT INTO t VALUES (1, 'a'), (1, 'b')",
            "SELECT g, v FROM t GROUP BY g",
        ],
    ),
    (
        "S7 DDL в транзакции и откат",
        ["BEGIN", "CREATE TABLE t (x)", "ROLLBACK", "SELECT count(*) FROM sqlite_master WHERE name = 't'"],
        ["BEGIN", "CREATE TEMP TABLE t (x int)", "ROLLBACK", PG_TEMP_TABLE],
    ),
    ("S8 булево значение", ["SELECT 1 = 1"], None),
    ("S8 TRUE как число", ["SELECT TRUE + 1"], None),
    (
        "S10 STRICT таблица",
        ["CREATE TABLE t (x INTEGER) STRICT", "INSERT INTO t VALUES ('abc')", "SELECT count(*) FROM t"],
        ["CREATE TEMP TABLE t (x INTEGER)", "INSERT INTO t VALUES ('abc')", "SELECT count(*) FROM t"],
    ),
    ("S11 конкатенация с NULL", ["SELECT 'a' || NULL IS NULL"], None),
    ("S12 целое сверх 64 бит", ["SELECT 9223372036854775807 + 1"], None),
]


def run_sqlite(script):
    conn = sqlite3.connect(":memory:", isolation_level=None)
    try:
        for sql in script[:-1]:
            conn.execute(sql)
        return repr(conn.execute(script[-1]).fetchall())
    except sqlite3.Error as err:
        return f"error {err.sqlite_errorcode} {err.sqlite_errorname}"
    finally:
        conn.close()


def run_postgres(conn, script):
    import psycopg

    try:
        with conn.cursor() as cur:
            for sql in script[:-1]:
                cur.execute(sql)
            cur.execute(script[-1])
            return repr(cur.fetchall())
    except psycopg.Error as err:
        return f"error {err.sqlstate}"
    finally:
        conn.rollback()
