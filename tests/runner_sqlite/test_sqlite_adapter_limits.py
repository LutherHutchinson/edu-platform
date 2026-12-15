"""WORK-M1B-002, срез 1, P2 и P3: ресурсы и сбои процесса"""

import os
import signal
import sys
import time

import pytest
from edu_runner.sqlite import process
from edu_runner.sqlite.process import Job, run_query
from sqlite_adapter_support import ENDLESS, LIMITS, LINUX, MB, arena  # noqa: F401

CTE = "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM c WHERE x < {n}) "


def run(a, script, limits=None, **kw):
    return run_query(a.root, a.db, script, {**LIMITS, **(limits or {})}, **kw)


def test_an_endless_query_stops_by_the_deadline_with_a_reason(arena):  # noqa: F811
    got = run(arena, ENDLESS)

    assert got["status"] == "timeout" and got["elapsed"] < LIMITS["timeout_ms"] / 1000 + 2
    assert run(arena, "SELECT 1")["status"] == "ok"


@pytest.mark.parametrize(
    "script",
    [
        "SELECT length(zeroblob(400000000))",
        CTE.format(n=1_000_000) + "SELECT length(group_concat(hex(randomblob(1000)))) FROM c",
        "SELECT 1 WHERE 1 = 1" + " AND 1 = 1" * 50_000,
    ],
    ids=["zeroblob", "heap", "long-sql"],
)
def test_memory_and_text_attacks_end_with_a_clean_limit(arena, script):  # noqa: F811
    got = run(arena, script)

    assert got["status"] in ("limit", "timeout"), got
    assert run(arena, "SELECT 1")["status"] == "ok"


def test_a_database_cannot_grow_past_its_quota(arena):  # noqa: F811
    got = run(
        arena,
        "CREATE TABLE t (x, pad); " + CTE.format(n=20000) + "INSERT INTO t SELECT x, hex(randomblob(500)) FROM c;",
    )

    assert got["status"] == "limit", got
    assert os.path.getsize(arena.db) <= LIMITS["max_db_bytes"]


def test_rows_and_bytes_are_truncated_with_a_reason(arena):  # noqa: F811
    rows = run(arena, CTE.format(n=1_000_000) + "SELECT x FROM c")
    wide = run(arena, CTE.format(n=200) + "SELECT hex(randomblob(50000)) FROM c")

    assert rows["status"] == "ok" and len(rows["rows"]) == LIMITS["max_rows"] and rows["truncated"] == "max_rows"
    assert wide["status"] == "ok" and wide["truncated"] == "max_bytes"


def test_a_nested_view_explosion_is_stopped_by_the_heap_limit(arena):  # noqa: F811
    views = ["CREATE TABLE t (a)", "CREATE VIEW v0 AS SELECT a FROM t"]
    views += [f"CREATE VIEW v{i} AS SELECT a FROM v{i - 1} UNION ALL SELECT a FROM v{i - 1}" for i in range(1, 26)]

    got = run(arena, "; ".join([*views, "SELECT count(*) FROM v25"]) + ";")

    assert got["status"] == "limit"


def test_an_intermediate_result_is_read_within_limits(arena):  # noqa: F811
    big = CTE.format(n=300000) + "SELECT hex(randomblob(100)) FROM c"

    got = run(arena, big + "; SELECT 1;", {"timeout_ms": 20_000})

    peak_mb = got["peak_kb"] / (MB if sys.platform == "darwin" else 1024)
    assert got["status"] == "ok" and peak_mb < 70


def test_a_killed_process_is_a_technical_failure_and_the_next_query_works(arena):  # noqa: F811
    job = Job(arena.root, arena.db, ENDLESS, {**LIMITS, "timeout_ms": 30_000})
    os.kill(job.pid, signal.SIGKILL)

    got = job.result()

    assert got["status"] == "infra_error" and got["reason"] == "signal_SIGKILL"
    assert run(arena, "SELECT 1")["status"] == "ok"


@LINUX
def test_the_cpu_limit_is_the_students_limit_not_an_infrastructure_failure(arena):  # noqa: F811
    got = run(arena, ENDLESS, {"timeout_ms": 30_000, "cpu_s": 1})

    assert got["status"] == "limit" and got["reason"] == "signal_SIGXCPU"


@LINUX
def test_the_process_memory_limit_holds(arena):  # noqa: F811
    bomb = CTE.format(n=1_000_000) + "SELECT length(group_concat(hex(randomblob(1000)))) FROM c"

    got = run(arena, bomb, {"mem_bytes": 128 * MB, "heap_bytes": 2000 * MB, "cpu_s": 20, "timeout_ms": 15_000})

    assert got["status"] in ("limit", "infra_error")
    assert run(arena, "SELECT 1")["status"] == "ok"


@pytest.mark.parametrize("body", ["import time; time.sleep(8)", "raise SystemExit(1)"])
def test_a_worker_that_never_gets_ready_fails_fast_even_for_a_big_query(arena, tmp_path, monkeypatch, body):  # noqa: F811
    fake = tmp_path / "worker.py"
    fake.write_text(body)
    monkeypatch.setattr(process, "WORKER", str(fake))
    monkeypatch.setattr(process, "READY_S", 1)

    job = Job(arena.root, arena.db, "SELECT '" + "x" * 200_000 + "'", LIMITS)
    got = job.result()

    assert got["status"] == "infra_error" and got["reason"] == "worker_not_ready" and got["elapsed"] < 5
    assert job.proc.poll() is not None


def test_a_slow_start_does_not_eat_the_students_deadline(arena, tmp_path, monkeypatch):  # noqa: F811
    real = process.WORKER
    slow = tmp_path / "slow.py"
    slow.write_text(
        "import time\ntime.sleep(3)\n"
        f"exec(compile(open({real!r}).read(), {real!r}, 'exec'), {{'__name__': '__main__', '__file__': {real!r}}})\n"
    )
    monkeypatch.setattr(process, "WORKER", str(slow))

    got = run(arena, ENDLESS)

    assert got["status"] == "timeout"


def test_no_process_is_left_behind(arena):  # noqa: F811
    run(arena, ENDLESS)
    time.sleep(0.1)

    assert all(proc.poll() is not None for proc in process.STARTED)
