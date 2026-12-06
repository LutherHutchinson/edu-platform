import json
import sqlite3
import threading
from dataclasses import dataclass

RESTARTED = {"code": "runner_restarted", "message": "execution state is unknown"}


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
            " generation INTEGER NOT NULL, status TEXT NOT NULL, error TEXT, pid INTEGER)"
        )
        # running в файле значит, что прежний процесс не дожил до результата
        self._query("UPDATE runs SET status = 'unknown', error = ? WHERE status = 'running'", json.dumps(RESTARTED))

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

    def sent(self, execution_id, pid):
        """pid сохраняется до отправки SQL: по нему backend можно остановить после сбоя runner."""
        self._query("UPDATE runs SET pid = ? WHERE execution_id = ?", pid, execution_id)

    def finish(self, execution_id, status, error=None, release=True):
        """Итог пишется один раз; pid остаётся, пока не доказано, что backend завершён."""
        query = (
            "UPDATE runs SET status = ?, error = ?, pid = CASE WHEN ? THEN NULL ELSE pid END"
            " WHERE execution_id = ? AND status = 'running'"
        )
        with self._lock:
            done = self._db.execute(query, (status, json.dumps(error) if error else None, release, execution_id))
            return done.rowcount == 1

    def release(self, execution_id):
        self._query("UPDATE runs SET pid = NULL WHERE execution_id = ?", execution_id)

    def suspects(self):
        """Запуски с неизвестным исходом, backend которых может быть жив."""
        query = "SELECT execution_id, pid, db FROM runs WHERE status = 'unknown' AND pid IS NOT NULL"
        return self._query(query)

    def blocked(self, db):
        query = "SELECT 1 FROM runs WHERE db = ? AND status = 'unknown' AND pid IS NOT NULL LIMIT 1"
        return bool(self._query(query, db))

    def _query(self, query, *params):
        with self._lock:
            return self._db.execute(query, params).fetchall()
