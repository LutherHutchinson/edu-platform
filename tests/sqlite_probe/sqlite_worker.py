"""Процесс-исполнитель SQLite для пробы WORK-M1B-001: один запрос на процесс, запрос приходит JSON в stdin."""

import json
import os
import resource
import signal
import sqlite3
import sys
import time

sys.path.insert(0, os.path.dirname(__file__))

from sqlite_sandbox import connect  # noqa: E402


def os_limits(limits):
    # на macOS RLIMIT_AS не действует; на Linux не применённый лимит значит запрос без защиты, это сбой
    signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
    # у CPU жёсткий предел на секунду выше мягкого: при равных Linux убивает SIGKILL без SIGXCPU
    for name, soft, hard in (
        ("RLIMIT_AS", limits["mem_bytes"], limits["mem_bytes"]),
        ("RLIMIT_CPU", limits["cpu_s"], limits["cpu_s"] + 1),
        ("RLIMIT_FSIZE", limits["fsize"], limits["fsize"]),
        ("RLIMIT_NOFILE", 16, 16),
    ):
        try:
            resource.setrlimit(getattr(resource, name), (soft, hard))
        except (ValueError, OSError):
            if sys.platform == "linux":
                raise


def collect(cur, max_rows, max_bytes):
    rows, size, reason = [], 0, None
    while reason is None:
        batch = cur.fetchmany(100)
        if not batch:
            break
        for row in batch:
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
    return rows, size, reason


CANCELLED = []


def classify(err):
    # по коду, а не по тексту: текст ошибки студент подделывает через RAISE в триггере
    if isinstance(err, sqlite3.DataError):
        # текст запроса длиннее SQLITE_LIMIT_SQL_LENGTH: Python бросает ошибку до движка, кода у неё нет
        return "limit"
    # ошибки, которые бросает сам Python (несколько операторов, привязки), кода движка не несут
    code = (getattr(err, "sqlite_errorcode", None) or 0) & 0xFF
    if code == sqlite3.SQLITE_INTERRUPT:
        return "cancelled" if CANCELLED else "timeout"
    if code in (sqlite3.SQLITE_TOOBIG, sqlite3.SQLITE_NOMEM, sqlite3.SQLITE_FULL, sqlite3.SQLITE_IOERR):
        return "limit"
    return "sql_error"


def execute(req):
    limits = req["limits"]
    conn = connect(req["db"], req["boundary"], limits, req["engine"])
    if req["engine"]:
        deadline = time.monotonic() + limits["timeout_ms"] / 1000
        conn.set_progress_handler(lambda: bool(CANCELLED) or time.monotonic() > deadline, 1000)
    try:
        for sql in req["statements"][:-1]:
            cur = conn.execute(sql)
            # результат промежуточных операторов отбрасывается, но читается тоже в пределах лимитов
            collect(cur, limits["max_rows"], limits["max_bytes"]) if req["engine"] else cur.fetchall()
        cur = conn.execute(req["statements"][-1])
        if req["engine"]:
            rows, size, reason = collect(cur, limits["max_rows"], limits["max_bytes"])
        else:
            rows = cur.fetchall()
            size, reason = sum(len(repr(r)) for r in rows), None
        return {"status": "ok", "rows": len(rows), "bytes": size, "truncated": reason}
    except sqlite3.Error as err:
        return {"status": classify(err), "error": str(err)}
    except (ValueError, OverflowError) as err:
        # текст, который нельзя передать движку (одиночный суррогат), ошибка запроса студента
        return {"status": "sql_error", "error": str(err)}
    except MemoryError:
        return {"status": "limit", "error": "memory"}
    finally:
        conn.close()


def peak_kb():
    # на Linux ru_maxrss после exec наследует пик родителя, VmHWM считает только этот процесс
    if sys.platform == "linux":
        with open("/proc/self/status") as f:
            for line in f:
                if line.startswith("VmHWM:"):
                    return int(line.split()[1])
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return rss // 1024 if sys.platform == "darwin" else rss


def main():
    req = json.load(sys.stdin)
    # отмену родитель шлёт сигналом, обработчик Python отрабатывает на очередном вызове progress_handler
    signal.signal(signal.SIGUSR1, lambda *_: CANCELLED.append(1))
    if req["os"]:
        os_limits(req["limits"])
    # родитель шлёт отмену только после этого сигнала: до установки обработчика SIGUSR1 убил бы процесс
    print("ready", file=sys.stderr, flush=True)
    result = execute(req)
    result["peak_kb"] = peak_kb()
    json.dump(result, sys.stdout)


if __name__ == "__main__":
    main()
