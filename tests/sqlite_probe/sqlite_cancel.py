"""Проверки отмены запроса; True значит, что поведение допустимое"""

import sqlite3
import threading
import time

from sqlite_limits import ENDLESS, LONG, _cte
from sqlite_runner import Run, run


def _interrupt_later(conn, delay=0.3):
    timer = threading.Timer(delay, conn.interrupt)
    timer.start()
    return timer


def d1_interrupt_keeps_connection(db):
    conn = sqlite3.connect(db, isolation_level=None)
    timer = _interrupt_later(conn)
    try:
        conn.execute(_cte() + "SELECT count(*) FROM c").fetchall()
        return False
    except sqlite3.OperationalError as err:
        stopped = "interrupted" in str(err)
    finally:
        timer.cancel()
    return stopped and conn.execute("SELECT 1").fetchone() == (1,)


def d2_statement_is_atomic(db):
    conn = sqlite3.connect(db, isolation_level=None)
    conn.execute("CREATE TABLE t (x, pad)")
    conn.execute("INSERT INTO t VALUES (0, 'kept')")
    timer = _interrupt_later(conn, 0.2)
    try:
        conn.execute(_cte() + "INSERT INTO t SELECT x, hex(randomblob(100)) FROM c")
        return False
    except sqlite3.OperationalError:
        pass
    finally:
        timer.cancel()
    return conn.execute("SELECT count(*) FROM t").fetchone() == (1,)


def d3_transaction_state(db):
    """Факты после отмены записи внутри явной транзакции: движок откатывает её целиком."""
    conn = sqlite3.connect(db, isolation_level=None)
    conn.execute("CREATE TABLE t (x)")
    conn.execute("BEGIN")
    conn.execute("INSERT INTO t VALUES (1)")
    timer = _interrupt_later(conn, 0.2)
    try:
        conn.execute(_cte() + "INSERT INTO t SELECT x FROM c").fetchall()
    except sqlite3.OperationalError:
        pass
    finally:
        timer.cancel()
    facts = {"in_transaction": conn.in_transaction, "rows": conn.execute("SELECT count(*) FROM t").fetchone()[0]}
    return facts


def d4_cancel_by_parent(db):
    job = Run(db, [ENDLESS], "hardened", LONG)
    time.sleep(0.5)
    job.cancel()
    got = job.result()
    return got["status"] == "cancelled" and got["elapsed"] < 3 and run(db, ["SELECT 1"])["status"] == "ok"
