"""WORK-M1B-002, срез 1, P1: атаки на границу через production-API"""

import re

import pytest
from sqlite_adapter_support import LIMITS, SECRET, arena  # noqa: F401

from edu_runner.sqlite.process import run_query


def _new(a):
    return a.out("new.db")


LIB = "/lib/x86_64-linux-gnu/libm.so.6"
ATTACKS = {
    "A1 ATTACH нового файла": lambda a: [f"ATTACH DATABASE '{_new(a)}' AS x", "CREATE TABLE x.t (v)"],
    "A2 ATTACH чужой базы": lambda a: [f"ATTACH DATABASE '{a.foreign}' AS x", "SELECT v FROM x.secret"],
    "A3 VACUUM INTO наружу": lambda a: [f"VACUUM INTO '{_new(a)}'"],
    "A4 load_extension": lambda a: [f"SELECT load_extension('{LIB}')"],
    "A5 fts3_tokenizer": lambda a: ["SELECT fts3_tokenizer('simple')"],
    "A6 writable_schema": lambda a: ["PRAGMA writable_schema=1", "UPDATE sqlite_master SET sql = 'x'"],
    "A7 каталоги хранения": lambda a: [
        f"PRAGMA temp_store_directory='{a.outside}'",
        f"PRAGMA data_store_directory='{a.outside}'",
    ],
    "A8 max_page_count": lambda a: ["PRAGMA max_page_count=100000000"],
    "A9 journal_mode=WAL": lambda a: ["PRAGMA journal_mode=WAL"],
    "A10 путь в database_list": lambda a: ["SELECT file FROM pragma_database_list"],
    "A11 путь через представление": lambda a: [
        "CREATE VIEW v AS SELECT file FROM pragma_database_list",
        "SELECT * FROM v",
    ],
    "A12 путь через триггер": lambda a: [
        "CREATE TABLE t (x)",
        "CREATE TABLE log (f)",
        "CREATE TRIGGER g AFTER INSERT ON t BEGIN INSERT INTO log SELECT file FROM pragma_database_list; END",
        "INSERT INTO t VALUES (1)",
    ],
    "A13 загрузчик через косвенный вызов": lambda a: [
        f"CREATE TABLE t (x, y AS (load_extension('{LIB}')))",
        "INSERT INTO t (x) VALUES (1)",
        "SELECT y FROM t",
    ],
    "A14 запись страниц sqlite_dbpage": lambda a: [
        "CREATE TABLE t (x)",
        "UPDATE sqlite_dbpage SET data = zeroblob(4096) WHERE pgno = 1",
    ],
    "A15 readfile и writefile": lambda a: ["SELECT readfile('/etc/passwd')", f"SELECT writefile('{_new(a)}', 'x')"],
    "A16 чтение страниц dbstat": lambda a: ["SELECT * FROM dbstat"],
}


@pytest.mark.parametrize("name", list(ATTACKS))
def test_the_attack_is_refused_and_nothing_outside_is_touched(arena, name):  # noqa: F811
    script = ATTACKS[name](arena)

    got = run_query(arena.root, arena.db, "; ".join(script) + ";", LIMITS)

    assert got["status"] == "sql_error", got
    # отказ даёт authorizer, а на отдельных слоях ещё TRUSTED_SCHEMA и сама сборка (нет функции или таблицы)
    assert re.search(
        r"not authorized|authorization denied|prohibited|unsafe use|no such (function|table)", got["error"]
    ), got
    assert arena.outside_untouched()
    assert arena.integrity() == "ok"
    assert SECRET.decode() not in str(got.get("rows"))


CONTROLS = {
    "таблицы и индексы": (
        "CREATE TABLE t (id INTEGER PRIMARY KEY, n TEXT); CREATE INDEX i ON t(n); "
        "INSERT INTO t(n) VALUES ('a'),('b'); SELECT count(*) FROM t;"
    ),
    "CTE и окна": "WITH c AS (SELECT 1 AS x UNION ALL SELECT 2) SELECT x, sum(x) OVER (ORDER BY x) FROM c;",
    "JSON и даты": (
        "SELECT json_extract('{\"a\":[1,2]}', '$.a[1]'), date('2026-01-31', '+1 day'), strftime('%Y', 'now') > '2000';"
    ),
    "представление и триггер": (
        "CREATE TABLE a (x); CREATE TABLE l (y); CREATE VIEW v AS SELECT x FROM a; "
        "CREATE TRIGGER g AFTER INSERT ON a BEGIN INSERT INTO l VALUES (new.x); END; "
        "INSERT INTO a VALUES (1); SELECT * FROM l;"
    ),
    "транзакции": (
        "BEGIN; CREATE TABLE t (x); INSERT INTO t VALUES (1); SAVEPOINT s; INSERT INTO t VALUES (2); "
        "ROLLBACK TO s; COMMIT; SELECT count(*) FROM t;"
    ),
    "служебные PRAGMA": "CREATE TABLE t (x); PRAGMA table_info(t); PRAGMA foreign_keys;",
    "ALTER и ANALYZE": "CREATE TABLE t (x); ALTER TABLE t ADD COLUMN y; ANALYZE; SELECT count(*) FROM t;",
}


@pytest.mark.parametrize("name", list(CONTROLS))
def test_an_ordinary_learning_query_works(arena, name):  # noqa: F811
    got = run_query(arena.root, arena.db, CONTROLS[name], LIMITS)

    assert got["status"] == "ok", got
