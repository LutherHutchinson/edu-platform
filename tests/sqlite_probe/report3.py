"""Таблица снимков под писателем: python report3.py; повторяет каждый способ несколько раз"""

import os
import sqlite3
import sys
import tempfile

sys.path.insert(0, os.path.dirname(__file__))

from sqlite_snapshot import METHODS, take, writer_progress  # noqa: E402

RUNS = 8


def main():
    print(f"python {sys.version.split()[0]}, sqlite {sqlite3.sqlite_version}")
    for mode in ("delete", "wal"):
        for method in METHODS:
            for kill in (False, True):
                bad, kinds = 0, set()
                for _ in range(RUNS):
                    with tempfile.TemporaryDirectory() as root:
                        found = take(os.path.join(root, "s.db"), mode, method, os.path.join(root, "x.db"), kill)
                    bad += bool(found)
                    kinds.update(p.split()[0] for p in found)
                tag = "после SIGKILL" if kill else "под писателем"
                print(f"{mode:7} {method:15} {tag:14} негодных {bad}/{RUNS} {sorted(kinds)}")
    for mode in ("delete", "wal"):
        for method in ("backup API", "VACUUM INTO"):
            with tempfile.TemporaryDirectory() as root:
                done, took = writer_progress(os.path.join(root, "s.db"), mode, method, os.path.join(root, "x.db"))
            print(f"{mode:7} {method:15} за {took:.2f} с писатель зафиксировал {done} транзакций")


if __name__ == "__main__":
    main()
