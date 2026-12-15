"""Таблица прохода атак среза 2 по слоям; запуск только в контейнере с лимитом памяти: python report2.py"""

import os
import sqlite3
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(__file__))

from sqlite_limits import ATTACKS, FAULTS, no_process_left  # noqa: E402
from sqlite_runner import MODES  # noqa: E402


def main():
    print(f"python {sys.version.split()[0]}, sqlite {sqlite3.sqlite_version}")
    print(f"{'атака':30}" + "".join(f"{mode:14}" for mode in MODES))
    for name, attack in ATTACKS.items():
        row = []
        for mode in MODES:
            with tempfile.TemporaryDirectory() as root:
                started = time.monotonic()
                breached = attack(os.path.join(root, "s.db"), mode, 8)
                row.append(f"{'ПРОБИТА' if breached else 'держит'} {time.monotonic() - started:4.1f}с")
        print(f"{name:30}" + "".join(f"{cell:14}" for cell in row))
    for name, fault in FAULTS.items():
        with tempfile.TemporaryDirectory() as root:
            print(f"{name:34} {'выдержал' if fault(os.path.join(root, 's.db')) else 'НЕ ВЫДЕРЖАЛ'}")
    print(f"висящих и зомби-процессов нет: {no_process_left()}")


if __name__ == "__main__":
    main()
