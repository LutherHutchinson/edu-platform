import datetime as dt
import json
import logging
import math
import threading
from collections import OrderedDict
from decimal import Decimal

import psycopg
from psycopg import pq
from psycopg.adapt import Transformer

log = logging.getLogger(__name__)

UNAVAILABLE = {"code": "unavailable", "message": "cluster is unavailable"}
KEPT_RESULTS = 256


class Executor:
    """Исполняет SQL в базе среды под её ролью; строки результата держит только в памяти."""

    def __init__(self, registry, cluster):
        self._registry = registry
        self._cluster = cluster
        self._running = {}
        self._results = OrderedDict()
        self._lock = threading.Lock()

    def start(self, req):
        done = threading.Event()
        with self._lock:
            self._running[req["execution_id"]] = done
        threading.Thread(target=self._run, args=(req, done), daemon=True).start()

    def wait(self, execution_id, wait_ms):
        with self._lock:
            done = self._running.get(execution_id)
        if done:
            done.wait(wait_ms / 1000)

    def result(self, execution_id):
        with self._lock:
            return self._results.get(execution_id)

    def _run(self, req, done):
        eid = req["execution_id"]
        try:
            status, error, result = self._execute(req)
        except Exception as err:
            # SQL после отправки мог исполниться, поэтому исход неизвестен, а не ошибка
            log.error("execution %s failed: %s", eid, type(err).__name__)
            status, error, result = "unknown", {"code": "internal", "message": "execution state is unknown"}, None
        with self._lock:
            if result is not None:
                self._results[eid] = result
                while len(self._results) > KEPT_RESULTS:
                    self._results.popitem(last=False)
        self._registry.finish(eid, status, error)
        with self._lock:
            self._running.pop(eid, None)
        done.set()

    def _execute(self, req):
        try:
            conn = self._cluster.connect(req["db_name"])
        except psycopg.Error:
            return "infra_error", UNAVAILABLE, None
        with conn:
            return _read(conn, req["sql"], req["limits"])


def _read(conn, sql, limits):
    pg = conn.pgconn
    pg.send_query(sql.encode())
    # строки читаются по одной: большая выборка не должна целиком попасть в память runner
    pg.set_single_row_mode()
    tx = Transformer(conn)
    out = _Out(limits)
    error = None
    while (res := pg.get_result()) is not None:
        if res.status == pq.ExecStatus.FATAL_ERROR:
            error = error or _error(res)
        elif error is None:
            out.add(res, tx, conn)
    if error:
        code = error["code"]
        unknown = code == "" or code.startswith(("08", "57P"))
        if unknown:
            return "unknown", {"code": "connection_lost", "message": "execution state is unknown"}, None
        return "sql_error", error, None
    return "succeeded", None, out.result()


class _Out:
    """Накапливает последний набор результатов под лимитами строк и байт."""

    def __init__(self, limits):
        self.max_rows, self.max_bytes = limits["max_rows"], limits["max_bytes"]
        self.fresh = False
        self._reset()

    def _reset(self):
        self.columns, self.rows, self.size, self.truncated, self.count = [], [], 2, False, 0
        self.fresh = False

    def add(self, res, tx, conn):
        if self.fresh:
            self._reset()
        st = res.status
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


def _error(res):
    def field(name):
        raw = res.error_field(name)
        return raw.decode() if raw else ""

    return {"code": field(pq.DiagnosticField.SQLSTATE), "message": field(pq.DiagnosticField.MESSAGE_PRIMARY)}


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
