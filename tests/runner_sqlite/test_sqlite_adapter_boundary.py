"""WORK-M1B-002, срез 1, P5, P6, P8: белый список функций, ключи и журнал, разбиение скрипта"""

import sqlite3

import pytest
from sqlite_adapter_support import LIMITS, arena  # noqa: F401

from edu_runner.sqlite import boundary
from edu_runner.sqlite.process import run_query
from edu_runner.sqlite.script import split_script

TRIGGER = "CREATE TRIGGER g AFTER INSERT ON t BEGIN INSERT INTO l VALUES (1); INSERT INTO l VALUES (2); END;"


@pytest.fixture
def conn(arena):  # noqa: F811
    conn = boundary.open_connection(arena.db, LIMITS)
    yield conn
    conn.close()


def test_every_function_of_the_build_is_decided():
    plain = sqlite3.connect(":memory:")
    built = {row[0].lower() for row in plain.execute("SELECT name FROM pragma_function_list")}

    undecided = built - boundary.ALLOWED_FUNCTIONS - boundary.DENIED_FUNCTIONS

    assert not undecided, f"новые функции сборки требуют решения: {sorted(undecided)}"


@pytest.mark.parametrize("name", sorted(boundary.DENIED_FUNCTIONS))
def test_a_denied_function_is_refused_even_if_the_build_defines_it(conn, name):
    conn.create_function(name, 1, lambda arg: b"")

    with pytest.raises(sqlite3.DatabaseError):
        conn.execute(f"SELECT {name}('x')")


def test_an_allowed_function_works(conn):
    assert conn.execute("SELECT upper('a'), json_extract('[1,2]', '$[1]')").fetchone() == ("A", 2)


def test_foreign_keys_are_on_and_the_student_cannot_change_them(conn):
    assert conn.execute("PRAGMA foreign_keys").fetchone() == (1,)
    for sql in ("PRAGMA foreign_keys=OFF", "PRAGMA main.foreign_keys=0", "PRAGMA foreign_keys(0)"):
        with pytest.raises(sqlite3.DatabaseError):
            conn.execute(sql)


def test_the_host_sets_the_journal_mode_and_the_student_cannot_change_it(arena):  # noqa: F811
    wal = sqlite3.connect(arena.db)
    wal.execute("PRAGMA journal_mode=WAL")
    wal.close()

    conn = boundary.open_connection(arena.db, LIMITS)

    assert sqlite3.connect(arena.db).execute("PRAGMA journal_mode").fetchone() == ("delete",)
    with pytest.raises(sqlite3.DatabaseError):
        conn.execute("PRAGMA journal_mode=WAL")
    conn.close()


@pytest.mark.parametrize(
    ("script", "parts"),
    [
        ("SELECT 1; SELECT 2;", 2),
        ("SELECT ';'; SELECT 2", 2),
        ("SELECT 1 -- a; b\n; SELECT 2", 2),
        ("/* ; */ SELECT 1; SELECT 2;", 2),
        (
            TRIGGER + " SELECT 1;",
            2,
        ),
        ("", 0),
        ("  ;  ", 0),
    ],
)
def test_a_script_is_split_without_cutting_strings_comments_and_triggers(script, parts):
    assert len(split_script(script)) == parts


def test_the_last_statement_gives_the_result_and_the_boundary_holds_for_each(arena):  # noqa: F811
    got = run_query(
        arena.root, arena.db, "CREATE TABLE t (x); INSERT INTO t VALUES (1), (2); SELECT x FROM t ORDER BY x;", LIMITS
    )
    attack = run_query(arena.root, arena.db, "SELECT 1; ATTACH DATABASE ':memory:' AS x; SELECT 2;", LIMITS)

    assert got["status"] == "ok" and got["rows"] == [[1], [2]] and got["columns"] == ["x"]
    assert attack["status"] == "sql_error"


@pytest.mark.parametrize(
    "script",
    [
        "ATtAcH DATABASE ':memory:' AS x",
        "/**/ATTACH/**/DATABASE ':memory:' AS x",
        "-- c\nATTACH DATABASE ':memory:' AS x",
    ],
)
def test_the_boundary_does_not_depend_on_the_text_of_the_query(arena, script):  # noqa: F811
    assert run_query(arena.root, arena.db, script, LIMITS)["status"] == "sql_error"
