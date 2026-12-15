"""Способы снять копию базы под писателем и проверка копии; True в check значит, что копия годна."""

import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import time

WRITER = os.path.join(os.path.dirname(__file__), "sqlite_writer.py")
TOTAL = 2000


class Writer:
    def __init__(self, db, mode):
        self.db = db
        self.proc = subprocess.Popen([sys.executable, WRITER, db, mode], stdout=subprocess.PIPE, text=True)
        assert self.proc.stdout.readline().strip() == "ready"
        self._wait_for_commits(5)

    def _wait_for_commits(self, count, limit_s=15):
        deadline = time.monotonic() + limit_s
        while self.ticks() < count:
            assert time.monotonic() < deadline, "writer made no progress"
            time.sleep(0.02)

    def ticks(self):
        conn = sqlite3.connect(self.db, timeout=30)
        try:
            return conn.execute("SELECT n FROM ticks").fetchone()[0]
        finally:
            conn.close()

    def stop(self, sig=signal.SIGTERM):
        self.proc.send_signal(sig)
        self.proc.wait()


def copy_main_file(src, dst):
    shutil.copyfile(src, dst)


def backup_api(src, dst):
    source = sqlite3.connect(src, timeout=30)
    target = sqlite3.connect(dst)
    try:
        source.backup(target)
    finally:
        target.close()
        source.close()


def vacuum_into(src, dst):
    conn = sqlite3.connect(src, timeout=30, isolation_level=None)
    try:
        conn.execute("VACUUM INTO ?", (dst,))
    finally:
        conn.close()


METHODS = {"copy main file": copy_main_file, "backup API": backup_api, "VACUUM INTO": vacuum_into}


def verdict(snap, ticks_before):
    """Возвращает список нарушений копии, пустой список значит копия годна."""
    problems = []
    try:
        conn = sqlite3.connect(snap)
        if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            problems.append("integrity_check")
        total = conn.execute("SELECT sum(v) FROM a").fetchone()[0]
        ticks = conn.execute("SELECT n FROM ticks").fetchone()[0]
        conn.close()
    except sqlite3.DatabaseError as err:
        return [f"unreadable: {err}"]
    if total != TOTAL:
        problems.append(f"sum {total}")
    if ticks < ticks_before:
        problems.append(f"lost commits {ticks_before - ticks}")
    return problems


def take(db, mode, method, snap, kill=False):
    writer = Writer(db, mode)
    try:
        before = writer.ticks()
        if kill:
            writer.stop(signal.SIGKILL)
        METHODS[method](db, snap)
        return verdict(snap, before)
    finally:
        if writer.proc.poll() is None:
            writer.stop()


def writer_progress(db, mode, method, snap):
    """Сколько транзакций писатель успел зафиксировать за время снимка."""
    writer = Writer(db, mode)
    try:
        before = writer.ticks()
        started = time.monotonic()
        METHODS[method](db, snap)
        took = time.monotonic() - started
        return writer.ticks() - before, took
    finally:
        writer.stop()
