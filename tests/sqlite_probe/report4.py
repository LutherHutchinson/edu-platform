"""Сравнение SQLite и PostgreSQL (в PG только временные таблицы и SELECT); без POSTGRES_PORT идёт только SQLite"""

import os
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(__file__))

from sqlite_semantics import CASES, run_postgres, run_sqlite  # noqa: E402


def connect_postgres():
    import psycopg

    return psycopg.connect(
        host="127.0.0.1",
        port=int(os.environ["POSTGRES_PORT"]),
        user=os.environ.get("POSTGRES_USER", "edu"),
        password=os.environ["POSTGRES_PASSWORD"],
        dbname=os.environ.get("POSTGRES_DB", "edu"),
    )


def main():
    conn = connect_postgres() if "POSTGRES_PORT" in os.environ else None
    print(f"sqlite {sqlite3.sqlite_version}, postgres {conn.info.server_version if conn else '-'}")
    for name, lite, pg in CASES:
        print(f"{name}\n   sqlite: {run_sqlite(lite)}")
        if conn:
            print(f"   pg:     {run_postgres(conn, pg or lite)}")


if __name__ == "__main__":
    main()
