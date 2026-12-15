"""WORK-M1B-002, срез 1, P4, P7, P9, P10, P11: статусы, версия Python, доказательство, путь базы, отмена"""

import os
import sqlite3
import sys

import pytest
from sqlite_adapter_support import ENDLESS, LIMITS, arena  # noqa: F401

from edu_runner.sqlite import boundary
from edu_runner.sqlite.process import Job, run_query


def run(a, script, limits=None):
    return run_query(a.root, a.db, script, {**LIMITS, **(limits or {})})


@pytest.mark.parametrize("word", ["interrupted", "out of memory", "disk is full", "string or blob too big"])
def test_a_student_cannot_forge_a_status_with_an_error_message(arena, word):  # noqa: F811
    trigger = f"CREATE TRIGGER g BEFORE INSERT ON t BEGIN SELECT RAISE(ABORT, '{word}'); END;"
    script = f"CREATE TABLE t (x); {trigger} INSERT INTO t VALUES (1);"

    assert run(arena, script)["status"] == "sql_error"


@pytest.mark.parametrize("sql", ["SELECT ?", "SELECT 1 FROM missing_table", "SELEC 1"])
def test_python_and_engine_errors_are_the_students_sql_errors(arena, sql):  # noqa: F811
    assert run(arena, sql)["status"] == "sql_error"


@pytest.mark.parametrize("sql", ["select '\\ud800'", "select 1 where 1 = 1 -- \\ud800", "select 1 \\udc80"])
def test_a_lone_surrogate_is_the_students_error(arena, sql):  # noqa: F811
    assert run(arena, sql.encode().decode("unicode_escape"))["status"] == "sql_error"


def test_an_error_carries_the_engine_code(arena):  # noqa: F811
    got = run(arena, "CREATE TABLE t (x INTEGER PRIMARY KEY); INSERT INTO t VALUES (1); INSERT INTO t VALUES (1);")

    assert got["status"] == "sql_error" and got["error_code"] & 0xFF == sqlite3.SQLITE_CONSTRAINT


def test_an_old_python_is_refused_with_a_reason(monkeypatch):
    monkeypatch.setattr(sys, "version_info", (3, 11, 9, "final", 0))

    with pytest.raises(boundary.UnsupportedRuntime, match="3.12"):
        boundary.require_runtime()


def test_the_result_carries_the_evidence(arena):  # noqa: F811
    got = run(arena, "SELECT 1")

    assert got["engine"] == "sqlite" and got["dialect"] == "sqlite" and got["profile"] == "student"
    assert got["engine_version"] == sqlite3.sqlite_version
    assert got["runtime_version"] == ".".join(map(str, sys.version_info[:3]))
    assert got["limits"]["max_rows"] == LIMITS["max_rows"]


def test_a_database_outside_the_root_is_refused(arena, tmp_path):  # noqa: F811
    link = os.path.join(arena.root, "link.db")
    os.symlink(arena.foreign, link)
    cases = [
        arena.foreign,
        os.path.join(arena.root, "..", "outside", "foreign.db"),
        link,
        arena.root,
        os.path.join(arena.root, "missing.db"),
    ]

    for path in cases:
        got = run_query(arena.root, path, "SELECT 1", LIMITS)
        assert got["status"] == "infra_error" and got["reason"] == "bad_database_path", path
    assert not os.path.exists(os.path.join(arena.root, "missing.db"))


def test_a_cancel_right_after_the_start_is_cancelled_not_timeout(arena):  # noqa: F811
    job = Job(arena.root, arena.db, ENDLESS, {**LIMITS, "timeout_ms": 30_000})
    job.cancel()

    assert job.result()["status"] == "cancelled"
