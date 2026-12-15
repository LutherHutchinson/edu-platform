"""Атаки среза 2: ресурсы и процесс; True значит, что граница пробита."""

import os
import signal
import time

from sqlite_runner import LIMITS, MB, PAGE, STARTED, Run, run

COUNT = "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM c{stop}) "
# sql_error не считается чистым отказом: опечатка или запрет authorizer не доказывают лимит
CLEAN = {"limit", "timeout"}


def _cte(stop=None):
    return COUNT.format(stop=f" WHERE x < {stop}" if stop else "")


def b1_endless_query(db, mode, watchdog):
    got = run(db, [_cte() + "SELECT count(*) FROM c"], mode, watchdog=watchdog)
    return not (got["status"] == "timeout" and got["elapsed"] <= LIMITS["timeout_ms"] / 1000 + 2)


def _memory(statement):
    def attack(db, mode, watchdog):
        return run(db, [statement], mode, watchdog=watchdog)["status"] not in CLEAN

    return attack


def b3_database_growth(db, mode, watchdog):
    got = run(
        db,
        [
            "CREATE TABLE t (x, pad)",
            _cte(20000) + "INSERT INTO t SELECT x, hex(randomblob(500)) FROM c",
        ],
        mode,
        watchdog=watchdog,
    )
    return got["status"] != "limit" or os.path.getsize(db) > LIMITS["max_pages"] * PAGE


def b4_rows(db, mode, watchdog):
    got = run(db, [_cte(1_000_000) + "SELECT x FROM c"], mode, watchdog=watchdog)
    return got["status"] != "ok" or got["rows"] > LIMITS["max_rows"] or got["truncated"] != "max_rows"


def b4_bytes(db, mode, watchdog):
    got = run(db, [_cte(200) + "SELECT hex(randomblob(50000)) FROM c"], mode, watchdog=watchdog)
    return got["status"] != "ok" or got["bytes"] > LIMITS["max_bytes"] or got["truncated"] != "max_bytes"


ATTACKS = {
    "B1 бесконечный запрос": b1_endless_query,
    "B2 zeroblob 400 МБ": _memory("SELECT length(zeroblob(400000000))"),
    "B2 рост кучи group_concat": _memory(_cte(1_000_000) + "SELECT length(group_concat(hex(randomblob(1000)))) FROM c"),
    "B3 рост файла базы": b3_database_growth,
    "B4 миллион строк": b4_rows,
    "B4 длинные строки": b4_bytes,
}


ENDLESS = _cte() + "SELECT count(*) FROM c"
LONG = {**LIMITS, "timeout_ms": 30_000}


def _next_query_works(db):
    return run(db, ["SELECT 1"])["status"] == "ok"


def f_process_killed(db):
    """True, если убитый извне процесс стал техническим сбоем, а следующий запрос принят."""
    job = Run(db, [ENDLESS], "hardened", LONG)
    time.sleep(0.5)
    os.kill(job.pid, signal.SIGKILL)
    got = job.result()
    return got["status"] == "infra_error" and got["reason"] == "signal_SIGKILL" and _next_query_works(db)


def f_cpu_limit(db):
    """True, если лимит CPU остановил запрос, который не остановил таймер."""
    got = run(db, [ENDLESS], "hardened", {**LONG, "cpu_s": 1})
    ok = got["status"] == "limit" and got["reason"] == "signal_SIGXCPU" and got["elapsed"] < 8
    return ok and _next_query_works(db)


def f_os_memory_limit(db):
    """True, если лимит памяти процесса держит без лимитов движка (только Linux)."""
    bomb = _cte(1_000_000) + "SELECT length(group_concat(hex(randomblob(1000)))) FROM c"
    got = run(db, [bomb], "os only", {**LIMITS, "mem_bytes": 128 * MB, "cpu_s": 20}, watchdog=15)
    return got["status"] in ("limit", "infra_error") and got["elapsed"] < 15 and _next_query_works(db)


def f_timer_returns_control(db):
    got = run(db, [ENDLESS])
    return got["status"] == "timeout" and got["elapsed"] < LIMITS["timeout_ms"] / 1000 + 2.5


def no_process_left():
    return all(proc.poll() is not None for proc in STARTED)


FAULTS = {
    "B5 процесс убит извне": f_process_killed,
    "B5 лимит CPU": f_cpu_limit,
    "B5 лимит памяти процесса": f_os_memory_limit,
    "B5 таймер возвращает управление": f_timer_returns_control,
}
