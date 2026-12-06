import sqlite3
import threading
from dataclasses import dataclass


@dataclass(frozen=True)
class Record:
    execution_id: str
    owner: tuple
    status: str


class Registry:
    """Реестр запусков одного экземпляра runner; переживает перезапуск процесса."""

    def __init__(self, path):
        self._lock = threading.Lock()
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._query(
            "CREATE TABLE IF NOT EXISTS runs (execution_id TEXT PRIMARY KEY, db TEXT NOT NULL,"
            " generation INTEGER NOT NULL, status TEXT NOT NULL)"
        )

    def find(self, execution_id):
        rows = self._query("SELECT db, generation, status FROM runs WHERE execution_id = ?", execution_id)
        return Record(execution_id, (rows[0][0], rows[0][1]), rows[0][2]) if rows else None

    def reserve(self, execution_id, owner):
        """Резервирует id до отправки SQL; True, если запись создана этим вызовом."""
        query = "INSERT OR IGNORE INTO runs (execution_id, db, generation, status) VALUES (?, ?, ?, 'running')"
        with self._lock:
            return self._db.execute(query, (execution_id, *owner)).rowcount == 1

    def _query(self, query, *params):
        with self._lock:
            return self._db.execute(query, params).fetchall()
