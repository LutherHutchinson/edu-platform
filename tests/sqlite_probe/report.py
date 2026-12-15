"""Таблица прохода атак на обычное соединение и на границу; запуск в образе: python report.py"""

import os
import sqlite3
import sys
import tempfile

sys.path.insert(0, os.path.dirname(__file__))

from sqlite_attacks import ATTACKS, Arena, run_controls  # noqa: E402
from sqlite_sandbox import open_baseline, open_sandboxed  # noqa: E402


def one(opener, attack):
    with tempfile.TemporaryDirectory() as root:
        arena = Arena(root)
        conn = opener(arena.db)
        try:
            return attack(conn, arena)
        finally:
            conn.close()


def main():
    print(f"python {sys.version.split()[0]}, sqlite {sqlite3.sqlite_version}")
    print(f"{'атака':44} {'без границы':12} {'с границей':12}")
    for name, attack in ATTACKS.items():
        row = ["ПРОШЛА" if one(opener, attack) else "отказ" for opener in (open_baseline, open_sandboxed)]
        print(f"{name:44} {row[0]:12} {row[1]:12}")
    with tempfile.TemporaryDirectory() as root:
        conn = open_sandboxed(Arena(root).db)
        for name, err in run_controls(conn).items():
            print(f"контроль {name:36} {'работает' if err is None else 'ОТКАЗ: ' + err}")


if __name__ == "__main__":
    main()
