import json
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from uuid import UUID

from edu_runner.capability import ADMIN_AUDIENCE, Rejected, verify
from edu_runner.sessions import Full, SessionError, Stale, Unavailable
from edu_runner.sqlite import admin as sqlite_admin

ENGINES = ("postgresql", "sqlite")
MAX_BODY = 1_000_000
MAX_DRAIN = 10_000_000
DB_NAME = re.compile(r"env_[0-9a-f]{16}")
FIELDS = {"execution_id", "db_name", "generation", "engine", "engine_version", "mode", "sql", "limits", "wait_ms"}
LIMITS = {"timeout_ms", "max_rows", "max_bytes"}
# без квоты идут проверочные копии
QUOTA = "max_db_bytes"
SESSION = re.compile(r"/v1/sessions/([0-9a-f-]{36})")
PATH = re.compile(r"/v1/executions/([0-9a-f-]{36})(/cancel)?")


class _Server(ThreadingHTTPServer):
    # с очередью 5 по умолчанию подключения при пике обрываются, а запуск получает unknown
    request_queue_size = 256


def make_server(addr, key, registry, executor, timeout=30, engine="postgresql", version=None, admin=None):
    """Допуск и учёт запусков здесь; executor (start, wait, result) исполняет SQL.

    Экземпляр обслуживает один движок; версию сверяют, если она известна экземпляру.
    """
    server = _Server(addr, type("Handler", (_Handler,), {"timeout": timeout}))
    server.daemon_threads = True
    server.key, server.registry, server.executor = key, registry, executor
    server.engine, server.version, server.admin = engine, version, admin
    return server


class _Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        found = PATH.fullmatch(self.path)
        if found and found.group(2):
            return self._cancel(found.group(1))
        if self.path == "/v1/admin" and self.server.admin is not None:
            return self._admin()
        if self.path not in ("/v1/executions", "/v1/sessions") or self._no_sessions(self.path):
            return self._reply(404, {"error": "not_found"})
        claims = self._claims()
        if claims is None:
            return
        raw = self._body()
        if raw is None:
            return
        if self.path == "/v1/sessions":
            return self._open_session(claims, raw)
        req = _parse(raw)
        if req is None:
            return self._reply(400, {"error": "invalid_request"})
        if not _matches(claims, req, "execution_id"):
            return self._reply(403, {"error": "capability_mismatch"})
        if refusal := self._engine_refusal(req):
            return self._reply(409, {"error": refusal})
        self._submit(req)

    def _admin(self):
        claims = self._claims(ADMIN_AUDIENCE)
        if claims is None:
            return
        raw = self._body()
        if raw is None:
            return
        fields = sqlite_admin.parse(raw)
        if fields is None:
            return self._reply(400, {"error": "invalid_request"})
        if not sqlite_admin.matches(claims, fields):
            return self._reply(403, {"error": "capability_mismatch"})
        self._reply(*self.server.admin.run(fields))

    def _no_sessions(self, path):
        # сессия это долгоживущее соединение с открытой транзакцией; у SQLite её нет
        return self.server.engine != "postgresql" and "/sessions" in path

    def _engine_refusal(self, req):
        """Чужой движок или версия отклоняются до записи в реестр."""
        if req["engine"] != self.server.engine or self.server.version not in (None, req["engine_version"]):
            return "engine_mismatch"
        if req["mode"] == "session" and self.server.engine != "postgresql":
            return "session_unsupported"
        return None

    def do_DELETE(self):
        found = SESSION.fullmatch(self.path)
        if not found or self._no_sessions(self.path):
            return self._reply(404, {"error": "not_found"})
        claims = self._claims()
        if claims is None:
            return
        sid = found.group(1)
        rec = self.server.registry.session_find(sid)
        if (
            rec is None
            or claims.get("session_id") != sid
            or rec.owner != (claims.get("db_name"), claims.get("generation"))
            or self.server.registry.current(rec.owner[0]) != rec.owner[1]
        ):
            return self._reply(404, {"error": "not_found"})
        try:
            status = self.server.executor.sessions.close(sid, rec.owner)
        except SessionError as err:
            return self._reply(409, {"error": err.code})
        self._reply(200, {"session_id": sid, "status": status})

    def _body(self):
        try:
            size = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            size = -1
        if size < 0:
            self.close_connection = True
            self._reply(400, {"error": "invalid_request"})
            return None
        if size > MAX_BODY:
            self._drain(size)
            self._reply(413, {"error": "too_large"})
            return None
        try:
            return self.rfile.read(size)
        except OSError:
            # клиент замолчал: обработчик не должен висеть дольше таймаута сокета
            self.close_connection = True
            self._reply(408, {"error": "timeout"})
            return None

    def _open_session(self, claims, raw):
        data = _parse_session(raw)
        if data is None:
            return self._reply(400, {"error": "invalid_request"})
        if not _matches(claims, data, "session_id"):
            return self._reply(403, {"error": "capability_mismatch"})
        try:
            outcome = self.server.executor.sessions.open(data["session_id"], (data["db_name"], data["generation"]))
        except Stale:
            return self._reply(409, {"error": "stale_generation"})
        except Full:
            return self._reply(429, {"error": "rate_limited"})
        except Unavailable:
            return self._reply(503, {"error": "unavailable"})
        reply = {
            "created": (201, {"session_id": data["session_id"], "status": "open"}),
            "exists": (200, {"session_id": data["session_id"], "status": "open"}),
            "conflict": (409, {"error": "binding_conflict"}),
            "unavailable": (409, {"error": "session_unavailable"}),
        }[outcome]
        self._reply(*reply)

    def do_GET(self):
        found = PATH.fullmatch(self.path)
        if not found and not self.path.startswith("/v1/executions"):
            return self._reply(404, {"error": "not_found"})
        rec = self._own(found.group(1) if found else None)
        if rec:
            self._reply(200, self._state(rec))

    def _cancel(self, eid):
        if self._own(eid):
            self.server.executor.cancel(eid)
            self._reply(200, self._state(self.server.registry.find(eid)))

    def _own(self, eid):
        """Запись запуска, если capability выдана на него и на его привязку; иначе ответ уже отправлен."""
        claims = self._claims()
        if claims is None:
            return None
        rec = self.server.registry.find(eid) if eid else None
        if (
            rec is None
            or claims.get("execution_id") != eid
            or rec.owner != (claims.get("db_name"), claims.get("generation"))
            or self.server.registry.current(rec.owner[0]) != rec.owner[1]
        ):
            self._reply(404, {"error": "not_found"})
            return None
        return rec

    def _submit(self, req):
        owner = (req["db_name"], req["generation"])
        eid = req["execution_id"]
        registry = self.server.registry
        if registry.find(eid) is None:
            if not registry.admit(req["db_name"], req["generation"]):
                return self._reply(409, {"error": "stale_generation"})
            if registry.blocked(req["db_name"]):
                return self._reply(409, {"error": "environment_blocked"})
        if registry.reserve(eid, owner):
            try:
                self.server.executor.start(req)
            except Full:
                registry.discard(eid)
                return self._reply(429, {"error": "rate_limited"})
            except SessionError as err:
                registry.discard(eid)
                return self._reply(404 if err.code == "not_found" else 409, {"error": err.code})
        rec = registry.find(eid)
        if rec is None:
            return self._reply(429, {"error": "rate_limited"})
        if rec.owner != owner:
            return self._reply(409, {"error": "binding_conflict"})
        self.server.executor.wait(eid, req["wait_ms"])
        rec = registry.find(eid)
        self._reply(202 if rec.status == "running" else 200, self._state(rec))

    def _state(self, rec):
        state = {"execution_id": rec.execution_id, "status": rec.status}
        if rec.error:
            state["error"] = rec.error
        if rec.status == "succeeded":
            state.update(self.server.executor.result(rec.execution_id) or {})
        return state

    def _claims(self, audience=None):
        auth = self.headers.get("Authorization", "")
        try:
            token = auth.removeprefix("Bearer ")
            return verify(token, self.server.key, audience) if audience else verify(token, self.server.key)
        except Rejected:
            self._reply(401, {"error": "invalid_capability"})

    def _drain(self, size):
        # клиент не должен получить сброс соединения вместо ответа
        left = min(size, MAX_DRAIN)
        while left > 0:
            chunk = self.rfile.read(min(left, 65536))
            if not chunk:
                break
            left -= len(chunk)
        self.close_connection = True

    def _reply(self, status, data):
        raw = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *args):
        pass


def _matches(claims, req, key):
    return all(claims.get(k) == req[k] for k in (key, "db_name", "generation"))


def _parse_session(raw):
    try:
        data = json.loads(raw)
        if not isinstance(data, dict) or set(data) != {"session_id", "db_name", "generation"}:
            return None
        ok = _canonical(data["session_id"]) and DB_NAME.fullmatch(data["db_name"]) and _int(data["generation"], 1)
    except (ValueError, TypeError, KeyError, AttributeError):
        return None
    return data if ok else None


def _parse(raw):
    try:
        data = json.loads(raw)
        if not isinstance(data, dict) or set(data) - FIELDS - {"session_id"} or FIELDS - set(data):
            return None
        ok = (
            _canonical(data["execution_id"])
            and DB_NAME.fullmatch(data["db_name"])
            and _int(data["generation"], 1)
            and data["engine"] in ENGINES
            and isinstance(data["engine_version"], str)
            and data["mode"] in ("statement", "session")
            and isinstance(data["sql"], str)
            and data["sql"]
            and _int(data["wait_ms"], 0)
            and isinstance(data["limits"], dict)
            and set(data["limits"]) - {QUOTA} == LIMITS
            and all(_int(v, 1) for v in data["limits"].values())
            and (data["mode"] == "statement" or _canonical(data.get("session_id")))
        )
    except (ValueError, TypeError, KeyError, AttributeError):
        return None
    return data if ok else None


def _int(value, low):
    return isinstance(value, int) and not isinstance(value, bool) and value >= low


def _canonical(value):
    """Только строчная форма с дефисами: иначе один UUID обходит идемпотентность записью другого вида."""
    return isinstance(value, str) and str(UUID(value)) == value
