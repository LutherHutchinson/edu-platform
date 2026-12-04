import contextlib
import logging
import threading
from dataclasses import dataclass

import cluster
import psycopg
from capability import AUDIENCE, Rejected, sign, verify
from registry import Registry

__all__ = ["AUDIENCE", "Rejected", "Request", "Result", "Runner", "sign"]

CANCEL_GRACE = 1.0
RETRY_INTERVAL = 1.0

log = logging.getLogger(__name__)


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
    error: str | None = None


class Runner:
    def __init__(self, key, registry, host=cluster.HOST, port=cluster.PORT):
        self._key = key
        self._addr = {"host": host, "port": port}
        self._envs = {}
        self._registry = Registry(registry)
        # строки результата на диск не пишутся, после перезапуска доступен только статус
        self._rows = {}
        self._lock = threading.Lock()
        self._closed = threading.Event()
        self._settle()
        # таймаут запроса должен сработать и без новых обращений к runner
        self._retrier = threading.Thread(target=self._retry, daemon=True)
        self._retrier.start()

    def close(self):
        self._closed.set()
        self._retrier.join()

    def register(self, env, replaces=None):
        with self._lock:
            if replaces:
                self._envs.pop(replaces.db, None)
            self._envs[env.db] = env

    def get(self, execution_id, token):
        claims = verify(token, self._key, {"audience": AUDIENCE, "execution_id": execution_id})
        owner = (claims.get("db_name"), claims.get("generation"))
        with self._lock:
            env = self._envs.get(owner[0])
            if env is None or env.generation != owner[1]:
                raise Rejected("generation")
            return self._lookup(execution_id, owner)

    def execute(self, req, token):
        owner = (req.db, req.generation)
        # проверка поколения и чтение записи идут под одной блокировкой, иначе между ними пролезет сброс
        with self._lock:
            self._authorize(req, token)
            if known := self._lookup(req.execution_id, owner):
                return known
        self._settle(owner)
        with self._lock:
            env = self._authorize(req, token)
            if known := self._lookup(req.execution_id, owner):
                return known
            if self._registry.suspects(owner):
                raise Rejected("environment_blocked")
            self._registry.reserve(req.execution_id, owner)
        # unknown остаётся, если исполнение упало непредвиденно: повторять SQL всё равно нельзя
        result, stopped = Result("unknown"), False
        try:
            result, stopped = self._run(env, req)
        finally:
            result = self._store(env, req.execution_id, result, stopped)
            if result.status == "unknown" and not stopped:
                self._settle(owner)
        return result

    def _settle(self, owner=None):
        """Пытается завершить backend запусков с неизвестным исходом."""
        for execution_id, pid, db in self._registry.suspects(owner):
            if self._closed.is_set():
                return
            try:
                # проверка отдельно: запрос мог закончиться сам, даже если остановить его не получается
                stopped = cluster.terminate_backend(pid, db) if cluster.backend_alive(pid, db) else None
            except psycopg.Error as err:
                log.warning("backend state unknown: execution=%s err=%r", execution_id, err)
                continue
            if stopped is not False:
                self._registry.release(execution_id)

    def _retry(self):
        while not self._closed.wait(RETRY_INTERVAL):
            # граница потока: после любой ошибки повторы должны продолжаться
            try:
                self._settle()
            except Exception:
                log.exception("retry of backend termination failed")

    def _lookup(self, execution_id, owner):
        record = self._registry.find(execution_id)
        if record is None:
            return None
        if record.owner != owner:
            raise Rejected("execution_id")
        return Result(record.status, self._rows.get(execution_id), record.error)

    def _store(self, env, execution_id, result, stopped):
        with self._lock:
            # среду успели сбросить: результат старого поколения наружу не отдаётся
            if self._envs.get(env.db) is not env:
                result = Result("unknown")
            self._rows[execution_id] = result.rows
            self._registry.finish(execution_id, result.status, result.error, stopped)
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
        """Возвращает результат и признак, что backend точно не продолжает запрос."""
        try:
            # без TLS, чтобы прокси в тестах видел запрос
            conn = cluster.connect(env.db, env.role, env.password, sslmode="disable", **self._addr)
        except psycopg.OperationalError:
            return Result("infra_error"), True
        with conn, _Watchdog(conn, req.timeout_ms / 1000) as dog:
            # pid пишется до отправки SQL, иначе после падения runner запрос не найти
            self._registry.sent(req.execution_id, conn.info.backend_pid)
            try:
                cur = conn.execute(req.sql)
                return Result("succeeded", cur.fetchall() if cur.description else None), True
            except psycopg.errors.QueryCanceled:
                return Result("cancelled"), True
            except psycopg.Error:
                # terminate мог ещё не вернуть подтверждение
                dog.stop()
                if dog.terminated:
                    return Result("cancelled"), True
                if not conn.broken:
                    return Result("sql_error"), True
                # связь потеряна после отправки: выполнился ли SQL, неизвестно
                if dog.failure:
                    log.warning("terminate failed: execution=%s err=%r", req.execution_id, dog.failure)
                    return Result("unknown", error="terminate_failed"), False
                return Result("unknown"), False


class _Watchdog:
    """Таймер runner: сначала отмена запроса, затем завершение backend."""

    def __init__(self, conn, timeout):
        self.terminated = False
        self.failure = None
        self._conn = conn
        self._pid = conn.info.backend_pid
        self._timeout = timeout
        self._done = threading.Event()
        self._thread = threading.Thread(target=self._watch, daemon=True)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *exc):
        self.stop()

    def stop(self):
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
        # граница потока: любая ошибка должна дойти до основного
        try:
            stopped = cluster.terminate_backend(self._pid, self._conn.info.dbname)
            self.terminated = stopped is True
            if stopped is False:
                self.failure = RuntimeError("termination not confirmed")
        except Exception as err:
            self.failure = err
        # без сбоя даём ответу или ошибке время дойти, дальше ждать нечего
        if self.failure is None and self._done.wait(CANCEL_GRACE):
            return
        if not self._done.is_set():
            cluster.disconnect(self._conn)
