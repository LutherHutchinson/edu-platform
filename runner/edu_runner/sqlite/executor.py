import logging
import math
import os
import threading
import time
from collections import OrderedDict

from edu_runner.sessions import Full, SessionError
from edu_runner.sqlite.process import Job

log = logging.getLogger(__name__)

KEPT_RESULTS = 256
MB = 1024 * 1024
# значения адаптера, которые запрос не задаёт; нагрузочные измерения в M1b не проводились
DEFAULTS = {"max_db_bytes": 50 * MB, "max_sql": 100_000, "max_length": MB, "heap_bytes": 64 * MB, "mem_bytes": 256 * MB}
# сбои до запуска SQL: запрос не исполнялся, поэтому это ошибка инфраструктуры, а не неизвестный исход
NOT_STARTED = {
    "spawn_failed",
    "bad_database_path",
    "multiple_links",
    "worker_not_ready",
    "database_open_failed",
    "unsupported_runtime",
}


def database_file(root, db_name, generation):
    """Файл базы по имени среды и поколению; имя и номер уже проверены сервером."""
    return os.path.join(root, db_name, f"g{generation}.db")


def adapter_limits(limits):
    seconds = math.ceil(limits["timeout_ms"] / 1000)
    # у процесса запас по процессору на секунду больше срока запроса
    return {**DEFAULTS, **limits, "cpu_s": seconds + 1}


class _Run:
    def __init__(self, req):
        self.req = req
        self.done = threading.Event()
        self.job = None
        self.cancelled = False
        self.lock = threading.Lock()


class SqliteExecutor:
    """Исполняет SQL процессом адаптера на файле базы среды; сессий у SQLite нет."""

    sessions = None

    def __init__(self, registry, root, version, ceilings, max_running=8, max_wait_ms=30_000, grace=3.0):
        self._registry = registry
        self._root = root
        self.version = version
        self._ceilings = ceilings
        self._max_running = max_running
        self._max_wait_ms = max_wait_ms
        self._grace = grace
        self._runs = {}
        self._frozen = {}
        self.freeze_wait = 5.0
        self.freeze_ttl = 600.0
        self.ceilings = ceilings
        self._results = OrderedDict()
        self._lock = threading.Lock()

    def close(self):
        pass

    def start(self, req):
        limits = {k: min(v, self._ceilings.get(k, v)) for k, v in req["limits"].items()}
        if "max_db_bytes" not in limits and "max_db_bytes" in self._ceilings:
            limits["max_db_bytes"] = self._ceilings["max_db_bytes"]
        run = _Run({**req, "limits": limits})
        with self._lock:
            if self._is_frozen((req["db_name"], req["generation"])):
                raise SessionError("environment_blocked")
            if len(self._runs) >= self._max_running:
                raise Full
            self._runs[req["execution_id"]] = run
        try:
            threading.Thread(target=self._run, args=(run,), daemon=True).start()
        except RuntimeError as err:
            # потоков нет: запрос не начат, слот возвращается, сервер ответит отказом
            with self._lock:
                self._runs.pop(req["execution_id"], None)
            raise Full from err

    def freeze(self, db_name, generation):
        """Новые запросы к базе отклоняются; True, если текущие успели завершиться за freeze_wait."""
        owner = (db_name, generation)
        with self._lock:
            self._frozen[owner] = time.monotonic() + self.freeze_ttl
        end = time.monotonic() + self.freeze_wait
        while time.monotonic() < end:
            with self._lock:
                if not any((r.req["db_name"], r.req["generation"]) == owner for r in self._runs.values()):
                    return True
            time.sleep(0.02)
        self.unfreeze(db_name, generation)
        return False

    def unfreeze(self, db_name, generation):
        with self._lock:
            self._frozen.pop((db_name, generation), None)

    def is_frozen(self, db_name, generation):
        with self._lock:
            return self._is_frozen((db_name, generation))

    def _is_frozen(self, owner):
        deadline = self._frozen.get(owner)
        if deadline is not None and deadline <= time.monotonic():
            del self._frozen[owner]
            return False
        return deadline is not None

    def wait(self, execution_id, wait_ms):
        with self._lock:
            run = self._runs.get(execution_id)
        if run:
            run.done.wait(min(wait_ms, self._max_wait_ms) / 1000)

    def cancel(self, execution_id):
        with self._lock:
            run = self._runs.get(execution_id)
        if run is None or run.done.is_set():
            return
        with run.lock:
            run.cancelled = True
            job = run.job
        if job:
            job.cancel()
        run.done.wait(self._grace + run.req["limits"]["timeout_ms"] / 1000)

    def result(self, execution_id):
        with self._lock:
            return self._results.get(execution_id)

    def _run(self, run):
        eid = run.req["execution_id"]
        try:
            status, error, result = outcome(run_job(run, self._root))
        except Exception as err:
            # после старта процесса SQL мог исполниться: исход неизвестен, а не ошибка
            log.error("execution %s failed: %s", eid, type(err).__name__)
            status, error, result = "unknown", {"code": "internal", "message": "unknown"}, None
        with self._lock:
            if result is not None:
                self._results[eid] = result
                while len(self._results) > KEPT_RESULTS:
                    self._results.popitem(last=False)
        if not self._registry.finish(eid, status, error):
            with self._lock:
                self._results.pop(eid, None)
        run.done.set()
        with self._lock:
            self._runs.pop(eid, None)


def run_job(run, root):
    req = run.req
    path = database_file(root, req["db_name"], req["generation"])
    try:
        job = Job(root, path, req["sql"], adapter_limits(req["limits"]))
    except OSError as err:
        # процесс не создан (нет pid, памяти): SQL не исполнялся
        log.error("worker spawn failed: %s", type(err).__name__)
        return {"status": "infra_error", "reason": "spawn_failed", "error": "worker process was not started"}
    with run.lock:
        run.job = job
        stop = run.cancelled
    if stop:
        job.cancel()
    return job.result()


def outcome(res):
    """Статус и результат runner по ответу адаптера."""
    status = res["status"]
    if status == "ok":
        columns = [{"name": name, "type": ""} for name in res["columns"]]
        table = {
            "columns": columns,
            "rows": res["rows"],
            "row_count": len(res["rows"]),
            "truncated": bool(res.get("truncated")),
        }
        return "succeeded", None, table
    if status == "sql_error":
        return "sql_error", {"code": "sql_error", "message": res.get("error", "")}, None
    if status == "limit":
        return "sql_error", {"code": "limit", "message": res.get("error") or res.get("reason", "limit")}, None
    if status == "timeout":
        return "cancelled", {"code": "timeout", "message": "stopped by runner: timeout"}, None
    if status == "cancelled":
        return "cancelled", {"code": "cancelled", "message": "stopped by runner: cancelled"}, None
    reason = res.get("reason", "")
    if status == "infra_error" and reason in NOT_STARTED:
        return "infra_error", {"code": reason, "message": res.get("error", reason)}, None
    return "unknown", {"code": reason or "unknown", "message": "execution state is unknown"}, None
