"""Писатель для пробы снимков: переносит единицу между двумя строками, сумма постоянна; argv: путь режим_журнала"""

import sqlite3
import sys
import time


def main(path, mode):
    conn = sqlite3.connect(path, isolation_level=None, timeout=30)
    conn.execute(f"PRAGMA journal_mode={mode}")
    conn.execute("PRAGMA synchronous=FULL")
    conn.execute("CREATE TABLE IF NOT EXISTS a (id INTEGER PRIMARY KEY, v INTEGER)")
    conn.execute("CREATE TABLE IF NOT EXISTS ticks (n INTEGER)")
    conn.execute("CREATE TABLE IF NOT EXISTS ballast (x)")
    if not conn.execute("SELECT count(*) FROM a").fetchone()[0]:
        conn.execute("INSERT INTO a VALUES (1, 1000), (2, 1000)")
        conn.execute("INSERT INTO ticks VALUES (0)")
        conn.execute(
            "WITH RECURSIVE c(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM c WHERE i<4000) "
            "INSERT INTO ballast SELECT hex(randomblob(2000)) FROM c"
        )
    print("ready", flush=True)
    while True:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("UPDATE a SET v = v - 1 WHERE id = 1")
        time.sleep(0.002)
        conn.execute("UPDATE a SET v = v + 1 WHERE id = 2")
        conn.execute("UPDATE ticks SET n = n + 1")
        conn.execute("COMMIT")


if __name__ == "__main__":
    main(*sys.argv[1:3])
