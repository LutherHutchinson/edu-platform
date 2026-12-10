import json
import sqlite3
import threading
from dataclasses import dataclass

RESTARTED = {"code": "runner_restarted", "message": "execution state is unknown"}


@dataclass(frozen=True)
class SessionRecord:
    owner: tuple
    status: str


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
        self._query(
            "CREATE TABLE IF NOT EXISTS sessions (session_id TEXT PRIMARY KEY, db TEXT NOT NULL,"
            " generation INTEGER NOT NULL, status TEXT NOT NULL, pid INTEGER)"
        )
        self._query("CREATE TABLE IF NOT EXISTS generations (db TEXT PRIMARY KEY, generation INTEGER NOT NULL)")
        # реестр не чистится: без этих индексов каждый запуск просматривает всю таблицу под общей блокировкой
        self._query("CREATE INDEX IF NOT EXISTS runs_suspect ON runs (db) WHERE status = 'unknown' AND pid IS NOT NULL")
        self._query(
            "CREATE INDEX IF NOT EXISTS sessions_suspect ON sessions (db) WHERE status = 'lost' AND pid IS NOT NULL"
        )
        # соединения сессий принадлежали прежнему процессу; их backend останавливает retrier
        self._query("UPDATE sessions SET status = 'lost' WHERE status = 'open'")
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

    def admit(self, db, generation):
        """Номер поколения базы только растёт: запрос с меньшим номером устарел."""
        with self._lock:
            row = self._db.execute("SELECT generation FROM generations WHERE db = ?", (db,)).fetchone()
            if row and generation < row[0]:
                return False
            if not row or generation > row[0]:
                self._db.execute("INSERT OR REPLACE INTO generations (db, generation) VALUES (?, ?)", (db, generation))
            return True

    def current(self, db):
        rows = self._query("SELECT generation FROM generations WHERE db = ?", db)
        return rows[0][0] if rows else None

    def discard(self, execution_id):
        """Снимает резервирование отклонённого запуска: SQL не отправлялся, повтор возможен."""
        self._query("DELETE FROM runs WHERE execution_id = ? AND status = 'running' AND pid IS NULL", execution_id)

    def session_find(self, session_id):
        rows = self._query("SELECT db, generation, status FROM sessions WHERE session_id = ?", session_id)
        return SessionRecord((rows[0][0], rows[0][1]), rows[0][2]) if rows else None

    def session_reserve(self, session_id, owner, pid):
        query = "INSERT OR IGNORE INTO sessions (session_id, db, generation, status, pid) VALUES (?, ?, ?, 'open', ?)"
        with self._lock:
            return self._db.execute(query, (session_id, *owner, pid)).rowcount == 1

    def session_set(self, session_id, status, release):
        query = "UPDATE sessions SET status = ?, pid = CASE WHEN ? THEN NULL ELSE pid END WHERE session_id = ?"
        self._query(query, status, release, session_id)

    def session_release(self, session_id):
        self._query("UPDATE sessions SET pid = NULL WHERE session_id = ?", session_id)

    def session_suspects(self):
        return self._query("SELECT session_id, pid, db FROM sessions WHERE status = 'lost' AND pid IS NOT NULL")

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
