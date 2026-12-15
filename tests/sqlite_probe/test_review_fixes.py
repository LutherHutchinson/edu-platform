"""Находки независимого ревью среза 4: подделка статусов, обход текста, функции файлов, длина SQL, гонка отмены"""

import sqlite3

import pytest
import sqlite_runner
from sqlite_cancel import ENDLESS, LONG
from sqlite_runner import Run, run
from sqlite_sandbox import open_sandboxed
from sqlite_snapshot import take


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "student.db")


@pytest.mark.parametrize("word", ["interrupted", "out of memory", "disk is full", "string or blob too big"])
def test_a_student_cannot_forge_a_status_with_an_error_message(db, word):
    trigger = f"CREATE TRIGGER g BEFORE INSERT ON t BEGIN SELECT RAISE(ABORT, '{word}'); END"

    got = run(db, ["CREATE TABLE t (x)", trigger, "INSERT INTO t VALUES (1)"])

    assert got["status"] == "sql_error"


def test_the_student_cannot_switch_foreign_keys_off(tmp_path):
    conn = open_sandboxed(str(tmp_path / "s.db"))

    assert conn.execute("PRAGMA foreign_keys").fetchone() is not None
    with pytest.raises(sqlite3.DatabaseError):
        conn.execute("PRAGMA foreign_keys=OFF")


@pytest.mark.parametrize("name", ["readfile", "writefile", "edit"])
def test_file_functions_are_denied_even_if_the_build_has_them(tmp_path, name):
    conn = open_sandboxed(str(tmp_path / "s.db"))
    conn.create_function(name, 1, lambda arg: b"")

    with pytest.raises(sqlite3.DatabaseError):
        conn.execute(f"SELECT {name}('/etc/passwd')")


@pytest.mark.parametrize(
    "sql",
    [
        "ATtAcH DATABASE ':memory:' AS x",
        "/**/ATTACH/**/DATABASE ':memory:' AS x",
        "-- c\nATTACH DATABASE ':memory:' AS x",
        "SELECT 1; ATTACH DATABASE ':memory:' AS x",
        "SELECT load_extension('x')",
        "SELECT LOAD_EXTENSION('x')",
    ],
)
def test_the_boundary_does_not_depend_on_the_text_of_the_query(tmp_path, sql):
    conn = open_sandboxed(str(tmp_path / "s.db"))

    with pytest.raises(sqlite3.Error):
        conn.execute(sql)


def test_a_huge_query_text_is_refused_as_a_limit(db):
    got = run(db, ["SELECT 1 WHERE 1 = 1" + " AND 1 = 1" * 50_000])

    assert got["status"] == "limit"


def test_a_cancel_right_after_the_start_is_not_lost(db):
    job = Run(db, [ENDLESS], "hardened", LONG)
    job.cancel()

    got = job.result()

    assert got["status"] == "cancelled"


def test_a_cpu_limit_is_the_students_limit_not_an_infrastructure_failure(db):
    got = run(db, [ENDLESS], "hardened", {**LONG, "cpu_s": 1})

    assert got["status"] == "limit" and got["reason"] == "signal_SIGXCPU"


def test_copying_the_main_file_in_wal_loses_commits(tmp_path):
    assert take(str(tmp_path / "s.db"), "wal", "copy main file", str(tmp_path / "x.db")) != []


@pytest.mark.parametrize("sql", ["SELECT 1; SELECT 2", "SELECT ?", "SELECT 1; ATTACH DATABASE ':memory:' AS x"])
def test_errors_raised_by_python_are_the_students_sql_errors(db, sql):
    assert run(db, [sql])["status"] == "sql_error"


@pytest.mark.parametrize("body", ["import time; time.sleep(60)", "raise SystemExit(1)"])
def test_a_worker_that_never_gets_ready_is_an_infrastructure_failure(db, tmp_path, monkeypatch, body):
    fake = tmp_path / "worker.py"
    fake.write_text(body)
    monkeypatch.setattr(sqlite_runner, "WORKER", str(fake))
    monkeypatch.setattr(sqlite_runner, "READY_S", 1)

    job = Run(db, ["SELECT 1"])
    job.cancel()
    got = job.result()

    assert got["status"] == "infra_error" and got["reason"] == "worker_not_ready" and got["elapsed"] < 5
