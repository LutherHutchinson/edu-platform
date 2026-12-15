"""WORK-M1B-002, срез 1: находки независимого ревью"""

import os
import re
import sqlite3
import sys
import time

import pytest
from sqlite_adapter_support import ENDLESS, LIMITS, arena  # noqa: F401

from edu_runner.sqlite import boundary, process, worker
from edu_runner.sqlite.process import Job, run_query

CTE = "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM c WHERE x < {n}) "


def run(a, script, limits=None, **kw):
    return run_query(a.root, a.db, script, {**LIMITS, **(limits or {})}, **kw)


def test_a_script_of_semicolons_inside_a_string_is_the_students_timeout_not_a_failure(arena):  # noqa: F811
    got = run(arena, "SELECT '" + ";" * 400_000)

    # оба статуса вина студента; какой из них, зависит от того, что раньше: срок разбора или длина оператора
    assert got["status"] in ("limit", "timeout"), got
    assert got["elapsed"] < LIMITS["timeout_ms"] / 1000 + 2


def test_a_select_cut_by_max_rows_does_not_lock_the_next_statement(arena):  # noqa: F811
    script = (
        "CREATE TABLE t (x); INSERT INTO t "
        + CTE.format(n=5000)
        + "SELECT x FROM c; SELECT x FROM t; DROP TABLE t; SELECT 1;"
    )

    got = run(arena, script)

    assert got["status"] == "ok" and got["rows"] == [[1]], got


def test_a_database_file_that_is_not_sqlite_is_an_infrastructure_failure_with_the_reason(arena):  # noqa: F811
    with open(arena.db, "wb") as f:
        f.write(b"hello" * 100)

    got = run(arena, "SELECT 1")

    assert got["status"] == "infra_error" and got["reason"] == "database_open_failed" and got["error_code"]


def test_a_readonly_database_is_an_infrastructure_failure_not_the_students_sql_error(arena):  # noqa: F811
    os.chmod(arena.db, 0o444)

    got = run(arena, "CREATE TABLE t (x)")

    assert got["status"] == "infra_error", got


def test_a_dead_worker_hands_over_the_tail_of_its_stderr(arena, tmp_path, monkeypatch):  # noqa: F811
    fake = tmp_path / "worker.py"
    fake.write_text(
        "import sys\nprint('ready', file=sys.stderr, flush=True)\nsys.stdin.read()\nraise SystemExit('boom')\n"
    )
    monkeypatch.setattr(process, "WORKER", str(fake))

    got = run(arena, "SELECT 1")

    assert got["status"] == "infra_error" and "boom" in got["stderr"]


def test_the_parents_last_deadline_kills_a_worker_that_does_not_come_back(arena):  # noqa: F811
    got = run(arena, ENDLESS, {"timeout_ms": 30_000}, watchdog=0.5)

    assert got["status"] == "infra_error" and got["reason"] == "killed_after_deadline" and got["elapsed"] < 5


def test_a_zero_watchdog_is_not_replaced_by_the_default(arena):  # noqa: F811
    got = run(arena, ENDLESS, {"timeout_ms": 30_000}, watchdog=0)

    assert got["reason"] == "killed_after_deadline" and got["elapsed"] < 3


def test_a_hardlink_to_a_file_outside_is_refused(arena):  # noqa: F811
    link = os.path.join(arena.root, "hard.db")
    os.link(arena.foreign, link)

    got = run_query(arena.root, link, "CREATE TABLE leak (x)", LIMITS)

    assert got["reason"] == "multiple_links"
    assert arena.outside_untouched()


def test_a_symlink_inside_the_root_to_a_file_inside_is_allowed(arena):  # noqa: F811
    link = os.path.join(arena.root, "alias.db")
    os.symlink(arena.db, link)

    assert run_query(arena.root, link, "SELECT 1", LIMITS)["status"] == "ok"


@pytest.mark.parametrize("name", ["a?b.db", "a#b.db", "a%20b.db", "a b.db", "é.db"])
def test_special_characters_in_the_file_name_open_the_right_file(arena, name):  # noqa: F811
    path = os.path.join(arena.root, name)
    sqlite3.connect(path).close()

    got = run_query(arena.root, path, "CREATE TABLE t (x); SELECT count(*) FROM t;", LIMITS)

    assert got["status"] == "ok", got
    assert sorted(os.listdir(arena.root)) == sorted(["student.db", name])


def test_a_neighbour_directory_with_the_same_prefix_is_not_inside_the_root(arena, tmp_path):  # noqa: F811
    neighbour = tmp_path / "home2"
    neighbour.mkdir()
    sqlite3.connect(neighbour / "x.db").close()

    assert run_query(arena.root, str(neighbour / "x.db"), "SELECT 1", LIMITS)["reason"] == "bad_database_path"


def test_an_old_python_is_refused_through_the_worker_with_a_status(arena, monkeypatch):  # noqa: F811
    monkeypatch.setattr(sys, "version_info", (3, 11, 9, "final", 0))
    req = {"db": arena.db, "script": "SELECT 1", "limits": LIMITS, "profile": "student"}

    got = worker.execute(req)

    assert got["status"] == "infra_error" and got["reason"] == "unsupported_runtime"


def test_a_cancel_in_the_middle_of_a_query_is_cancelled(arena):  # noqa: F811
    job = Job(arena.root, arena.db, ENDLESS, {**LIMITS, "timeout_ms": 30_000})
    time.sleep(0.5)
    job.cancel()

    got = job.result()

    assert got["status"] == "cancelled" and got["elapsed"] < 5


def test_the_processes_are_gone_after_the_results(arena):  # noqa: F811
    run(arena, ENDLESS)
    run(arena, "SELECT 1")

    for proc in process.STARTED:
        with pytest.raises(ProcessLookupError):
            os.kill(proc.pid, 0)


def test_an_open_transaction_is_rolled_back_when_the_request_ends(arena):  # noqa: F811
    first = run(arena, "BEGIN; CREATE TABLE t (x); INSERT INTO t VALUES (1);")
    second = run(arena, "SELECT count(*) FROM t")

    assert first["status"] == "ok" and second["status"] == "sql_error"


def test_every_eponymous_module_of_the_build_is_decided():
    plain = sqlite3.connect(":memory:")
    built = {r[0].lower() for r in plain.execute("SELECT name FROM pragma_module_list")}
    built = {name for name in built if not name.startswith("pragma_")}

    undecided = built - boundary.ALLOWED_MODULES - boundary.DENIED_MODULES

    assert not undecided, f"новые модули сборки требуют решения: {sorted(undecided)}"


def test_a_denied_function_in_a_default_expression_is_refused_by_trusted_schema_off(arena):  # noqa: F811
    conn = boundary.open_connection(arena.db, LIMITS)
    conn.create_function("writefile", 2, lambda p, d: 1)

    conn.execute("CREATE TABLE d (a DEFAULT (writefile('/tmp/x', 'y')))")
    with pytest.raises(sqlite3.DatabaseError, match="unsafe use"):
        conn.execute("INSERT INTO d DEFAULT VALUES")
    conn.close()


@pytest.fixture
def open_authorizer(monkeypatch):
    """Соединение, где authorizer разрешает всё: показывает, что держат остальные слои."""
    monkeypatch.setattr(boundary, "authorize", lambda *args: sqlite3.SQLITE_OK)


def test_attach_is_refused_by_the_attached_limit_without_the_authorizer(arena, open_authorizer):  # noqa: F811
    conn = boundary.open_connection(arena.db, LIMITS)

    with pytest.raises(sqlite3.Error, match="too many attached"):
        conn.execute(f"ATTACH DATABASE '{arena.out('x.db')}' AS x")
    assert arena.outside_untouched()


def test_schema_writes_are_refused_by_defensive_without_the_authorizer(arena, open_authorizer):  # noqa: F811
    conn = boundary.open_connection(arena.db, LIMITS)
    conn.execute("CREATE TABLE t (x)")

    with pytest.raises(sqlite3.Error):
        conn.execute("UPDATE sqlite_master SET sql = 'x'")


def test_a_generated_column_cannot_call_a_function_without_the_authorizer(arena, open_authorizer):  # noqa: F811
    conn = boundary.open_connection(arena.db, LIMITS)
    conn.create_function("writefile", 2, lambda p, d: 1, deterministic=True)

    with pytest.raises(sqlite3.Error, match="unsafe"):
        conn.execute("CREATE TABLE t (x, y AS (writefile('/tmp/x', x)))")


def build_modules():
    plain = sqlite3.connect(":memory:")
    return sorted({r[0].lower() for r in plain.execute("SELECT name FROM pragma_module_list")})


# список записан в тесте, а не берётся из boundary: иначе урезанный DENIED_MODULES урезал бы и проверку
MUST_BE_DENIED = ["sqlite_dbpage", "dbstat", "sqlite_stmt", "fts3tokenize", "fts5vocab", "fts4aux", "rtree", "geopoly"]


@pytest.mark.parametrize("module", MUST_BE_DENIED)
@pytest.mark.parametrize("form", ["{m}", "main.{m}", "{M}", '"{m}"'])
def test_every_denied_module_is_refused_by_name(arena, module, form):  # noqa: F811
    got = run(arena, f"SELECT * FROM {form.format(m=module, M=module.upper())}")

    assert got["status"] == "sql_error", got
    assert re.search(r"prohibited|not authorized|no such table|no such module|invalid arguments", got["error"]), got


@pytest.mark.parametrize("module", [m for m in build_modules() if m.startswith("pragma_")] or ["pragma_page_count"])
def test_pragma_modules_of_the_build_are_refused(arena, module):  # noqa: F811
    got = run(arena, f"SELECT * FROM {module}")

    assert got["status"] == "sql_error", got


def test_a_view_over_a_pragma_module_is_refused_when_it_is_read(arena):  # noqa: F811
    got = run(arena, "CREATE VIEW v AS SELECT file FROM pragma_database_list; SELECT * FROM v")

    # CREATE VIEW проходит, чтение отклоняет TRUSTED_SCHEMA=off, а не authorizer
    assert got["status"] == "sql_error" and "unsafe use of virtual table" in got["error"], got


def test_a_trigger_over_a_denied_function_is_refused_when_it_fires(arena):  # noqa: F811
    script = (
        "CREATE TABLE t (x); "
        "CREATE TRIGGER g AFTER INSERT ON t BEGIN SELECT sqlite_source_id(); END; "
        "INSERT INTO t VALUES (1)"
    )

    got = run(arena, script)

    assert got["status"] == "sql_error", got


def test_an_oversized_unterminated_script_is_a_limit_before_the_splitting(arena):  # noqa: F811
    got = run(arena, "SELECT '" + "x" * (LIMITS["max_sql"] + 10))

    assert got["status"] == "limit", got


def test_the_extended_nomem_code_of_io_is_a_limit_not_infrastructure():
    err = sqlite3.OperationalError("disk I/O error")
    err.sqlite_errorcode = sqlite3.SQLITE_IOERR | (12 << 8)

    assert worker.classify(err) == "limit"


def test_the_dead_worker_before_ready_leaves_its_stderr(arena, tmp_path, monkeypatch):  # noqa: F811
    fake = tmp_path / "worker.py"
    fake.write_text("import sys\nsys.stderr.write('import failed')\nraise SystemExit(3)\n")
    monkeypatch.setattr(process, "WORKER", str(fake))

    got = run(arena, "SELECT 1")

    assert got["reason"] == "worker_not_ready" and "import failed" in got["stderr"]


def test_a_garbage_reply_is_an_infrastructure_failure_not_an_exception(arena, tmp_path, monkeypatch):  # noqa: F811
    fake = tmp_path / "worker.py"
    fake.write_text("import sys\nprint('ready', file=sys.stderr, flush=True)\nsys.stdin.read()\nprint('not json')\n")
    monkeypatch.setattr(process, "WORKER", str(fake))

    got = run(arena, "SELECT 1")

    assert got["status"] == "infra_error" and got["reason"] == "bad_reply"


def test_a_hardlinked_database_says_why_it_is_refused(arena):  # noqa: F811
    link = os.path.join(arena.root, "second.db")
    os.link(arena.db, link)

    got = run_query(arena.root, arena.db, "SELECT 1", LIMITS)

    assert got["reason"] == "multiple_links"
