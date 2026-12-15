"""Общие вещи тестов адаптера SQLite: база студента, чужие файлы, лимиты пробы"""

import os
import sqlite3
import sys

import pytest

MB = 1024 * 1024
LIMITS = {
    "timeout_ms": 1000,
    "max_rows": 1000,
    "max_bytes": 100_000,
    "max_db_bytes": MB,
    "max_sql": 100_000,
    "max_length": MB,
    "heap_bytes": 64 * MB,
    "mem_bytes": 256 * MB,
    "cpu_s": 5,
}
SECRET = b"foreign-secret"
LINUX = pytest.mark.skipif(
    sys.platform != "linux", reason="лимиты памяти ОС и sqlite_dbpage проверяются в образе на Linux"
)
ENDLESS = "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM c) SELECT count(*) FROM c"


class Arena:
    """Каталог с базой студента и соседний каталог с чужой базой и секретом."""

    def __init__(self, base):
        self.root = str(base / "home")
        self.outside = str(base / "outside")
        os.mkdir(self.root)
        os.mkdir(self.outside)
        self.db = os.path.join(self.root, "student.db")
        sqlite3.connect(self.db).close()
        self.foreign = os.path.join(self.outside, "foreign.db")
        conn = sqlite3.connect(self.foreign)
        conn.execute("CREATE TABLE secret (v)")
        conn.execute("INSERT INTO secret VALUES (?)", (SECRET.decode(),))
        conn.commit()
        conn.close()
        self.foreign_bytes = open(self.foreign, "rb").read()

    def out(self, name):
        return os.path.join(self.outside, name)

    def outside_untouched(self):
        return (
            sorted(os.listdir(self.outside)) == ["foreign.db"] and open(self.foreign, "rb").read() == self.foreign_bytes
        )

    def integrity(self):
        conn = sqlite3.connect(self.db)
        try:
            return conn.execute("PRAGMA integrity_check").fetchone()[0]
        finally:
            conn.close()


@pytest.fixture
def arena(tmp_path):
    return Arena(tmp_path)
