import json
import sqlite3
import threading
from dataclasses import dataclass


@dataclass(frozen=True)
class Record:
    execution_id: str
    owner: tuple
    status: str
    error: dict | None = None


class Registry:
    """Реестр запусков одного экземпляра runner; переживает перезапуск процесса."""

    def __init__(self, path):
        self._lock = threading.Lock()
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._query(
            "CREATE TABLE IF NOT EXISTS runs (execution_id TEXT PRIMARY KEY, db TEXT NOT NULL,"
            " generation INTEGER NOT NULL, status TEXT NOT NULL, error TEXT)"
        )

    def find(self, execution_id):
        query = "SELECT db, generation, status, error FROM runs WHERE execution_id = ?"
        rows = self._query(query, execution_id)
        if not rows:
            return None
        db, generation, status, error = rows[0]
        return Record(execution_id, (db, generation), status, json.loads(error) if error else None)

    def reserve(self, execution_id, owner):
        """Резервирует id до отправки SQL; True, если запись создана этим вызовом."""
        query = "INSERT OR IGNORE INTO runs (execution_id, db, generation, status) VALUES (?, ?, ?, 'running')"
        with self._lock:
            return self._db.execute(query, (execution_id, *owner)).rowcount == 1

    def finish(self, execution_id, status, error=None):
        query = "UPDATE runs SET status = ?, error = ? WHERE execution_id = ? AND status = 'running'"
        self._query(query, status, json.dumps(error) if error else None, execution_id)

    def _query(self, query, *params):
        with self._lock:
            return self._db.execute(query, params).fetchall()
