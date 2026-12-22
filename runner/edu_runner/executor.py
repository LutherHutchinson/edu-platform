import datetime as dt
import json
import logging
import math
import re
import select
import threading
from collections import OrderedDict
from contextlib import nullcontext
from decimal import Decimal

import psycopg
from psycopg import pq
from psycopg.adapt import Transformer

from edu_runner.sessions import Full, Sessions

log = logging.getLogger(__name__)

UNAVAILABLE = {"code": "unavailable", "message": "cluster is unavailable"}
KEPT_RESULTS = 256


HARMLESS = {"SELECT", "SET", "SHOW", "BEGIN", "START", "RESET"}
CEILINGS = {"timeout_ms": 30_000, "max_rows": 10_000, "max_bytes": 5_000_000}
CONNECT_WAIT = 7.0
COPY_STATUSES = (pq.ExecStatus.COPY_IN, pq.ExecStatus.COPY_OUT, pq.ExecStatus.COPY_BOTH)
COPY_REFUSED = {"code": "0A000", "message": "COPY is not supported"}
# имена с pg_catalog: студент может подменить search_path и завести свои функции
DB_SIZE = "SELECT pg_catalog.pg_database_size(pg_catalog.current_database())"
# TRUNCATE сюда нельзя: его триггер может дописать данные
DROP_TABLE = re.compile(r"\s*DROP\s+TABLE\s", re.IGNORECASE)
ROLLBACK = re.compile(r"\s*ROLLBACK\b", re.IGNORECASE)


class _Run:
    def __init__(self, req):
        self.req = req
        self.done = threading.Event()
        self.ready = threading.Event()
        self.halted = threading.Event()
        self.pid = None
        self.session = None
        self.reason = None
        self.finished = False
        self.confirmed = False
        self.lock = threading.Lock()


class Executor:
    """Исполняет SQL в базе среды под её ролью; таймер и остановка принадлежат runner."""

    def __init__(
        self,
        registry,
        cluster,
        retry_every=1.0,
        grace=1.0,
        deadline=3.0,
        max_running=8,
        max_sessions=32,
        session_ttl=50.0,
        ceilings=None,
        max_wait_ms=30_000,
    ):
        self._registry = registry
        self._cluster = cluster
        self._max_running = max_running
        self._ceilings = ceilings or CEILINGS
        self._max_wait_ms = max_wait_ms
        self.sessions = Sessions(registry, cluster, session_ttl, max_sessions)
        self._grace = grace
        self._deadline = deadline
        self._runs = {}
        self._results = OrderedDict()
        self._lock = threading.Lock()
        self._closed = threading.Event()
        self._retry_every = retry_every
        self._retrier = threading.Thread(target=self._retry, daemon=True)
        self._retrier.start()

    def close(self):
        self._closed.set()
        self._retrier.join()

    def start(self, req):
        """Full при исчерпанном лимите, SessionError при недоступной сессии; тогда ничего не запущено."""
        limits = {k: min(v, self._ceilings.get(k, v)) for k, v in req["limits"].items()}
        run = _Run({**req, "limits": limits})
        with self._lock:
            if len(self._runs) >= self._max_running:
                raise Full
            if req["mode"] == "session":
                run.session = self.sessions.acquire(req["session_id"], (req["db_name"], req["generation"]))
            self._runs[req["execution_id"]] = run
        threading.Thread(target=self._run, args=(run,), daemon=True).start()

    def wait(self, execution_id, wait_ms):
        with self._lock:
            run = self._runs.get(execution_id)
        if run:
            run.done.wait(min(wait_ms, self._max_wait_ms) / 1000)

    def cancel(self, execution_id):
        with self._lock:
            run = self._runs.get(execution_id)
        if run and not run.done.is_set():
            self._halt(run, "cancelled")
            run.done.wait(self._grace + self._deadline + CONNECT_WAIT)

    def result(self, execution_id):
        with self._lock:
            return self._results.get(execution_id)

    def _retry(self):
        """Остановка неподтверждённых backend идёт без новых обращений к runner, по очереди."""
        while not self._closed.is_set():
            try:
                self._sweep()
            except Exception as err:
                log.error("retry pass failed: %s", type(err).__name__)
            self._closed.wait(self._retry_every)

    def _sweep(self):
        control = self._cluster.control
        for eid, pid, db in self._registry.suspects():
            if control.stop(pid, db, self._deadline):
                self._registry.release(eid)
        for sid, pid, db in self._registry.session_suspects():
            if control.stop(pid, db, self._deadline):
                self._registry.session_release(sid)
        self.sessions.expire()

    def _run(self, run):
        eid = run.req["execution_id"]
        try:
            status, error, result, release = self._execute(run)
        except Exception as err:
            # SQL после отправки мог исполниться, поэтому исход неизвестен, а не ошибка
            log.error("execution %s failed: %s", eid, type(err).__name__)
            status, error, result, release = "unknown", {"code": "internal", "message": "unknown"}, None, False
            if run.session:
                self.sessions.lose(run.session)
        finally:
            run.ready.set()
        with self._lock:
            if result is not None:
                self._results[eid] = result
                while len(self._results) > KEPT_RESULTS:
                    self._results.popitem(last=False)
        if not self._registry.finish(eid, status, error, release):
            with self._lock:
                self._results.pop(eid, None)
        run.done.set()
        with self._lock:
            self._runs.pop(eid, None)

    def _execute(self, run):
        if run.session:
            if refusal := self._quota_refusal(run):
                self.sessions.release(run.session)
                return refusal
            kind, outcome = self._go(run, run.session.conn)
            if kind == "lost":
                self.sessions.lose(run.session)
            else:
                self.sessions.release(run.session)
            return outcome
        try:
            conn = self._cluster.connect(run.req["db_name"])
        except psycopg.Error:
            return "infra_error", UNAVAILABLE, None, True
        with conn:
            return self._quota_refusal(run, conn) or self._go(run, conn)[1]

    def _quota_refusal(self, run, conn=None):
        """Исход без отправки SQL, если база больше квоты или её размер не узнать; иначе None."""
        quota = run.req["limits"].get("max_db_bytes")
        if quota is None:
            return None
        try:
            # в сессии отдельное соединение: запрос в её транзакции взял бы снимок раньше команды студента
            with nullcontext(conn) if conn else self._cluster.connect(run.req["db_name"]) as own:
                size = own.execute(DB_SIZE).fetchone()[0]
        except psycopg.Error:
            return "infra_error", UNAVAILABLE, None, True
        if size <= quota or _frees_space(run):
            return None
        message = (
            f"База занимает {_mb(size)} МБ, квота {_mb(quota)} МБ: "
            "сейчас работают только ROLLBACK и, вне транзакции, DROP TABLE, каждая отдельным запросом без комментариев"
        )
        return "sql_error", {"code": "quota_exceeded", "message": message}, None, True

    def _go(self, run, conn):
        """Запись pid до отправки SQL; отмена, пришедшая раньше, снимает отправку совсем."""
        req = run.req
        run.pid = conn.info.backend_pid
        self._registry.sent(req["execution_id"], run.pid)
        run.ready.set()
        with run.lock:
            if run.reason:
                run.finished = True
                return "idle", self._outcome(run, "sql_error", {"code": "57014"}, None, False)
        timer = threading.Timer(req["limits"]["timeout_ms"] / 1000, self._halt, [run, "timeout"])
        timer.daemon = True
        timer.start()
        try:
            kind, error, result, risky = _read(conn, req["sql"], req["limits"])
        finally:
            with run.lock:
                run.finished = True
            timer.cancel()
        return kind, self._outcome(run, kind, error, result, risky)

    def _outcome(self, run, kind, error, result, risky):
        if kind == "succeeded":
            return "succeeded", None, result, True
        if kind == "infra_error":
            return "infra_error", error, None, True
        if kind == "sql_error":
            if error["code"] == "57014" and run.reason:
                if risky:
                    return "unknown", PARTIAL, None, True
                return "cancelled", {"code": run.reason, "message": f"stopped by runner: {run.reason}"}, None, True
            return "sql_error", error, None, True
        if run.reason:
            run.halted.wait(self._grace + 2 * self._deadline + 1)
            if run.confirmed:
                return "unknown", {"code": "terminated", "message": "backend was terminated"}, None, True
        return "unknown", {"code": "connection_lost", "message": "execution state is unknown"}, None, False

    def _halt(self, run, reason):
        """Сначала отмена, после паузы принудительное завершение; без подтверждения среда блокируется."""
        with run.lock:
            if run.reason or run.finished:
                return
            run.reason = reason
        try:
            if not run.ready.wait(CONNECT_WAIT) or run.pid is None:
                return
            db = run.req["db_name"]
            control = self._cluster.control
            with run.lock:
                # под замком: команда сессии не завершится, пока отмена в пути, и не получит чужую отмену
                if run.finished:
                    return
                control.cancel(run.pid, db, self._deadline)
            if run.done.wait(self._grace):
                return
            run.confirmed = control.stop(run.pid, db, self._deadline)
            if not run.confirmed:
                error = {"code": "stop_unconfirmed", "message": "execution state is unknown"}
                self._registry.finish(run.req["execution_id"], "unknown", error, release=False)
        finally:
            run.halted.set()


PARTIAL = {"code": "partial", "message": "earlier commands of the request may have been applied"}


def _read(conn, sql, limits):
    pg = conn.pgconn
    pg.send_query(sql.encode())
    # строки читаются по одной: большая выборка не должна целиком попасть в память runner
    pg.set_single_row_mode()
    tx = Transformer(conn)
    out = _Out(limits)
    error = None
    raised = False
    copy = False
    try:
        while (res := _next(pg)) is not None:
            if res.status in COPY_STATUSES:
                copy = True
                _refuse_copy(conn, res.status)
            elif res.status == pq.ExecStatus.FATAL_ERROR:
                if error is None:
                    error, raised = _error(res), _raised(res)
            elif error is None:
                out.add(res, tx, conn)
    except psycopg.OperationalError:
        return "lost", None, None, out.risky
    if copy:
        return "sql_error", COPY_REFUSED, None, out.risky
    if error is None:
        return "succeeded", None, out.result(), out.risky
    # RAISE даёт любой SQLSTATE по желанию студента, по такому коду о сервере судить нельзя
    if raised:
        return "sql_error", error, None, out.risky
    code = error["code"]
    if code == "" or code.startswith(("08", "57P")):
        return "lost", None, None, out.risky
    return "infra_error" if _server_fault(code) else "sql_error", error, None, out.risky


def _frees_space(run):
    sql = run.req["sql"].rstrip("; \t\r\n")
    # без точки с запятой внутри это заведомо одна команда
    if ";" in sql:
        return False
    if ROLLBACK.match(sql):
        return True
    # внутри транзакции место освободит только COMMIT, а он сверх квоты запрещён
    idle = not run.session or run.session.conn.info.transaction_status == pq.TransactionStatus.IDLE
    return idle and DROP_TABLE.match(sql) is not None


def _mb(size):
    return math.ceil(size / 1024 / 1024)


def _server_fault(code):
    # 53400 это temp_file_limit самого запроса
    return code != "53400" and code.startswith(("53", "58", "XX"))


class _Out:
    """Накапливает последний набор результатов под лимитами строк и байт."""

    def __init__(self, limits):
        self.max_rows, self.max_bytes = limits["max_rows"], limits["max_bytes"]
        self.fresh = False
        self.risky = False
        self._reset()

    def _reset(self):
        self.columns, self.rows, self.size, self.truncated, self.count = [], [], 2, False, 0
        self.fresh = False

    def add(self, res, tx, conn):
        if self.fresh:
            self._reset()
        st = res.status
        if st in (pq.ExecStatus.COMMAND_OK, pq.ExecStatus.TUPLES_OK) and _tag(res) not in HARMLESS:
            self.risky = True
        if st == pq.ExecStatus.COMMAND_OK:
            self._reset()
            self.count = res.command_tuples or 0
            self.fresh = True
        elif st == pq.ExecStatus.SINGLE_TUPLE:
            self._columns(res, conn)
            self._row(res, tx)
        elif st == pq.ExecStatus.TUPLES_OK:
            self._columns(res, conn)
            self.fresh = True

    def _columns(self, res, conn):
        if self.columns or res.nfields == 0:
            return
        types = conn.adapters.types
        for i in range(res.nfields):
            info = types.get(res.ftype(i))
            self.columns.append({"name": res.fname(i).decode(), "type": info.name if info else str(res.ftype(i))})

    def _row(self, res, tx):
        if self.truncated:
            return
        tx.set_pgresult(res)
        row = [_json(v) for v in tx.load_row(0, tuple)]
        extra = len(json.dumps(row)) + (2 if self.rows else 0)
        if len(self.rows) >= self.max_rows or self.size + extra > self.max_bytes:
            self.truncated = True
            return
        self.rows.append(row)
        self.size += extra

    def result(self):
        count = len(self.rows) if self.columns else self.count
        return {"columns": self.columns, "rows": self.rows, "row_count": count, "truncated": self.truncated}


def _refuse_copy(conn, status):
    """COPY через runner не поддерживается: поток данных нельзя оставлять без читателя, иначе поток зависнет."""
    pg = conn.pgconn
    if status == pq.ExecStatus.COPY_IN:
        pg.put_copy_end(b"COPY is not supported")
        return
    conn.cancel()
    while True:
        size, _ = pg.get_copy_data(1)
        if size < 0:
            return
        if size == 0:
            select.select([pg.socket], [], [], 1)
            pg.consume_input()


def _next(pg):
    """Ждёт ответ через select: блокирующий get_result у psycopg держит GIL и замораживает весь runner."""
    while pg.is_busy():
        select.select([pg.socket], [], [])
        pg.consume_input()
    return pg.get_result()


def _tag(res):
    return (res.command_status or b"").decode().split(" ")[0]


def _error(res):
    def field(name):
        raw = res.error_field(name)
        return raw.decode() if raw else ""

    return {"code": field(pq.DiagnosticField.SQLSTATE), "message": field(pq.DiagnosticField.MESSAGE_PRIMARY)}


def _raised(res):
    return res.error_field(pq.DiagnosticField.SOURCE_FUNCTION) == b"exec_stmt_raise"


def _json(value):
    if value is None or isinstance(value, bool | int | str):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, dt.date | dt.time):
        return value.isoformat()
    if isinstance(value, bytes | memoryview):
        return "\\x" + bytes(value).hex()
    if isinstance(value, list | tuple):
        return [_json(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _json(v) for k, v in value.items()}
    return str(value)
