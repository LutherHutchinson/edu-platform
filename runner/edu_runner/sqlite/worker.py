"""Процесс-исполнитель SQLite: один запрос на процесс. Запрос приходит JSON в stdin, ответ JSON в stdout."""

import json
import math
import os
import resource
import signal
import sqlite3
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from edu_runner.sqlite.boundary import UnsupportedRuntime, open_connection  # noqa: E402
from edu_runner.sqlite.script import ScriptTooLong, ScriptTooSlow, split_script  # noqa: E402

CANCELLED = []
BATCH = 100


def os_limits(limits):
    signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
    fsize = limits.get("fsize", 4 * limits["max_db_bytes"])
    # у CPU жёсткий предел на секунду выше мягкого: при равных Linux убивает SIGKILL без SIGXCPU
    for name, soft, hard in (
        ("RLIMIT_AS", limits["mem_bytes"], limits["mem_bytes"]),
        ("RLIMIT_CPU", limits["cpu_s"], limits["cpu_s"] + 1),
        ("RLIMIT_FSIZE", fsize, fsize),
        ("RLIMIT_NOFILE", 16, 16),
    ):
        try:
            resource.setrlimit(getattr(resource, name), (soft, hard))
        except (ValueError, OSError):
            # на macOS RLIMIT_AS не действует; на Linux не применённый лимит значит запрос без защиты
            if sys.platform == "linux":
                raise


def cell(value):
    if isinstance(value, bytes):
        return {"blob_hex": value.hex()}
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    return value


def collect(cur, max_rows, max_bytes):
    rows, size, reason = [], 0, None
    while reason is None:
        batch = cur.fetchmany(BATCH)
        if not batch:
            break
        for row in batch:
            row = [cell(v) for v in row]
            extra = len(repr(row))
            if len(rows) >= max_rows:
                reason = "max_rows"
            elif size + extra > max_bytes:
                reason = "max_bytes"
            else:
                rows.append(row)
                size += extra
                continue
            break
    return rows, reason


def classify(err):
    if isinstance(err, sqlite3.DataError):
        # текст запроса длиннее SQLITE_LIMIT_SQL_LENGTH: Python бросает ошибку до движка, кода у неё нет
        return "limit"
    # ошибки, которые бросает сам Python (привязки, несколько операторов), кода движка не несут
    full = getattr(err, "sqlite_errorcode", None) or 0
    code = full & 0xFF
    if full == sqlite3.SQLITE_IOERR | (12 << 8):
        # SQLITE_IOERR_NOMEM: нехватка памяти на уровне ОС, например при упоре в RLIMIT_AS
        return "limit"
    if code == sqlite3.SQLITE_INTERRUPT:
        return "cancelled" if CANCELLED else "timeout"
    if code in (sqlite3.SQLITE_TOOBIG, sqlite3.SQLITE_NOMEM, sqlite3.SQLITE_FULL):
        return "limit"
    # база только для чтения, не открывается, сбой ввода-вывода: студент этого не вызывает
    if code in (sqlite3.SQLITE_READONLY, sqlite3.SQLITE_CANTOPEN, sqlite3.SQLITE_NOTADB, sqlite3.SQLITE_IOERR):
        return "infra_error"
    return "sql_error"


def peak_kb():
    # ru_maxrss после fork+exec несёт пик памяти родителя; VmHWM относится к текущему образу процесса
    try:
        with open("/proc/self/status") as f:
            for line in f:
                if line.startswith("VmHWM:"):
                    return int(line.split()[1])
    except OSError:
        pass
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss


def evidence(req):
    return {
        "engine": "sqlite",
        "engine_version": sqlite3.sqlite_version,
        "runtime_version": ".".join(map(str, sys.version_info[:3])),
        "dialect": "sqlite",
        "profile": req["profile"],
        "limits": req["limits"],
    }


def run_statements(conn, statements, limits):
    columns, rows, truncated = [], [], None
    for sql in statements:
        cur = conn.execute(sql)
        # результат промежуточных операторов отбрасывается, но читается тоже в пределах лимитов
        rows, truncated = collect(cur, limits["max_rows"], limits["max_bytes"])
        # недочитанный курсор держит таблицу и блокирует следующий DDL
        cur.close()
        columns = [d[0] for d in cur.description or ()]
    return {"status": "ok", "columns": columns, "rows": rows, "truncated": truncated}


def execute(req):
    limits = req["limits"]
    try:
        conn = open_connection(req["db"], limits)
    except UnsupportedRuntime as err:
        return {"status": "infra_error", "reason": "unsupported_runtime", "error": str(err)}
    except sqlite3.Error as err:
        code = getattr(err, "sqlite_errorcode", None)
        return {"status": "infra_error", "reason": "database_open_failed", "error": str(err), "error_code": code}
    deadline = time.monotonic() + limits["timeout_ms"] / 1000
    conn.set_progress_handler(lambda: bool(CANCELLED) or time.monotonic() > deadline, 1000)
    try:
        return run_statements(conn, split_script(req["script"], deadline, limits["max_sql"]), limits)
    except sqlite3.Error as err:
        return {"status": classify(err), "error": str(err), "error_code": getattr(err, "sqlite_errorcode", None)}
    except (ValueError, OverflowError) as err:
        # текст, который нельзя передать движку (одиночный суррогат), ошибка запроса студента
        return {"status": "sql_error", "error": str(err), "error_code": None}
    except ScriptTooLong:
        return {"status": "limit", "error": "statement is longer than max_sql"}
    except ScriptTooSlow:
        return {"status": "timeout", "error": "script splitting exceeded the deadline"}
    except MemoryError:
        return {"status": "limit", "error": "memory"}
    finally:
        conn.close()


def main():
    req = json.load(sys.stdin)
    # отмену родитель шлёт сигналом, обработчик Python отрабатывает на очередном вызове progress_handler
    signal.signal(signal.SIGUSR1, lambda *_: CANCELLED.append(1))
    os_limits(req["limits"])
    # родитель шлёт отмену только после этого сигнала: до установки обработчика SIGUSR1 убил бы процесс
    print("ready", file=sys.stderr, flush=True)
    result = execute(req)
    result |= evidence(req)
    result["peak_kb"] = peak_kb()
    json.dump(result, sys.stdout)


if __name__ == "__main__":
    main()
