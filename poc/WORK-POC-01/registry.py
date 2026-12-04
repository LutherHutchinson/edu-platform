import sqlite3
import threading
from dataclasses import dataclass


@dataclass(frozen=True)
class Record:
    owner: tuple
    status: str
    error: str | None


class Registry:
    """Реестр запусков одного экземпляра runner, переживает его перезапуск."""

    def __init__(self, path):
        self._lock = threading.Lock()
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._query(
            "CREATE TABLE IF NOT EXISTS runs (execution_id TEXT PRIMARY KEY, db TEXT NOT NULL,"
            " generation INTEGER NOT NULL, status TEXT NOT NULL, error TEXT, pid INTEGER)"
        )
        # running в файле значит, что прежний процесс не дожил до результата
        self._query("UPDATE runs SET status = 'unknown' WHERE status = 'running'")

    def find(self, execution_id):
        rows = self._query("SELECT db, generation, status, error FROM runs WHERE execution_id = ?", execution_id)
        if not rows:
            return None
        db, generation, status, error = rows[0]
        return Record((db, generation), status, error)

    def reserve(self, execution_id, owner):
        query = "INSERT INTO runs (execution_id, db, generation, status) VALUES (?, ?, ?, 'running')"
        self._query(query, execution_id, *owner)

    def sent(self, execution_id, pid):
        self._query("UPDATE runs SET pid = ? WHERE execution_id = ?", pid, execution_id)

    def finish(self, execution_id, status, error, stopped):
        query = "UPDATE runs SET status = ?, error = ?, pid = CASE WHEN ? THEN NULL ELSE pid END WHERE execution_id = ?"
        self._query(query, status, error, stopped, execution_id)

    def suspects(self, owner=None):
        """Запуски с неизвестным исходом, backend которых может быть жив."""
        query = "SELECT execution_id, pid, db, generation FROM runs WHERE status = 'unknown' AND pid IS NOT NULL"
        rows = self._query(query)
        return [(eid, pid, db) for eid, pid, db, gen in rows if owner in (None, (db, gen))]

    def release(self, execution_id):
        self._query("UPDATE runs SET pid = NULL WHERE execution_id = ?", execution_id)

    def _query(self, query, *params):
        with self._lock:
            return self._db.execute(query, params).fetchall()
