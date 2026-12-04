import contextlib
import threading
from dataclasses import dataclass

import cluster
import psycopg
from capability import AUDIENCE, Rejected, sign, verify

__all__ = ["AUDIENCE", "Rejected", "Request", "Result", "Runner", "sign"]

CANCEL_GRACE = 1.0


@dataclass(frozen=True)
class Request:
    execution_id: str
    db: str
    generation: int
    sql: str
    timeout_ms: int = 5000


@dataclass(frozen=True)
class Result:
    status: str
    rows: list | None = None


class Runner:
    def __init__(self, key, host=cluster.HOST, port=cluster.PORT):
        self._key = key
        self._addr = {"host": host, "port": port}
        self._envs = {}
        self._results = {}
        self._lock = threading.Lock()

    def register(self, env, replaces=None):
        if replaces:
            self._envs.pop(replaces.db, None)
        self._envs[env.db] = env

    def get(self, execution_id):
        return self._results.get(execution_id)

    def execute(self, req, token):
        env = self._authorize(req, token)
        with self._lock:
            if req.execution_id in self._results:
                return self._results[req.execution_id]
            self._results[req.execution_id] = Result("running")
        # unknown остаётся, если исполнение упало непредвиденно: повторять SQL всё равно нельзя
        result = Result("unknown")
        try:
            result = self._run(env, req)
        finally:
            self._results[req.execution_id] = result
        return result

    def _authorize(self, req, token):
        env = self._envs.get(req.db)
        if env is None:
            raise Rejected("environment")
        expected = {
            "audience": AUDIENCE,
            "execution_id": req.execution_id,
            "db_name": req.db,
            "generation": env.generation,
        }
        verify(token, self._key, expected)
        if req.generation != env.generation:
            raise Rejected("generation")
        return env

    def _run(self, env, req):
        try:
            # без TLS, чтобы прокси в тестах видел запрос
            conn = cluster.connect(env.db, env.role, env.password, sslmode="disable", **self._addr)
        except psycopg.OperationalError:
            return Result("infra_error")
        with conn, _Watchdog(conn, req.timeout_ms / 1000) as dog:
            try:
                cur = conn.execute(req.sql)
                return Result("succeeded", cur.fetchall() if cur.description else None)
            except psycopg.errors.QueryCanceled:
                return Result("cancelled")
            except psycopg.Error:
                if dog.terminated:
                    return Result("cancelled")
                # связь потеряна после отправки: выполнился ли SQL, неизвестно
                return Result("unknown" if conn.broken else "sql_error")


class _Watchdog:
    """Таймер runner: сначала отмена запроса, затем завершение backend."""

    def __init__(self, conn, timeout):
        self.terminated = False
        self._conn = conn
        self._pid = conn.info.backend_pid
        self._timeout = timeout
        self._done = threading.Event()
        self._thread = threading.Thread(target=self._watch, daemon=True)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *exc):
        self._done.set()
        self._thread.join()

    def _watch(self):
        if self._done.wait(self._timeout):
            return
        # если отмена не дошла, ниже всё равно будет terminate
        with contextlib.suppress(psycopg.Error):
            self._conn.cancel_safe(timeout=CANCEL_GRACE)
        if self._done.wait(CANCEL_GRACE):
            return
        self.terminated = True
        cluster.terminate_backend(self._pid)
