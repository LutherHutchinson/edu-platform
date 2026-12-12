import http.client
import json
from dataclasses import dataclass
from urllib.parse import urlsplit

from django.conf import settings

from modules.environments.contracts import CHECK
from modules.execution.capability import TTL, issue

CONNECT_TIMEOUT = 3.0


class RunnerUnavailable(Exception):
    """sent=False: запрос до runner не дошёл; True: мог дойти, исход неизвестен, повторять нельзя."""

    def __init__(self, sent):
        super().__init__("runner is unavailable")
        self.sent = sent


@dataclass(frozen=True)
class Reply:
    status: int
    body: dict


class RunnerClient:
    def __init__(self, url, key, margin=3.0, ttl=TTL):
        parts = urlsplit(url)
        if parts.scheme != "http":
            raise ValueError("runner url must use plain http inside the private network")
        self._host, self._port = parts.hostname, parts.port or 80
        self._key = key
        self._margin = margin
        self._ttl = ttl

    def execute(self, req):
        token = issue(
            self._key,
            ttl=self._ttl,
            db_name=req["db_name"],
            generation=req["generation"],
            execution_id=req["execution_id"],
        )
        return self._call("POST", "/v1/executions", token, req, req["wait_ms"] / 1000)

    def state(self, execution_id, db_name, generation):
        return self._call("GET", f"/v1/executions/{execution_id}", self._exec_token(execution_id, db_name, generation))

    def cancel(self, execution_id, db_name, generation):
        token = self._exec_token(execution_id, db_name, generation)
        return self._call("POST", f"/v1/executions/{execution_id}/cancel", token, wait=10.0)

    def open_session(self, session_id, db_name, generation):
        body = {"session_id": session_id, "db_name": db_name, "generation": generation}
        return self._call("POST", "/v1/sessions", self._session_token(session_id, db_name, generation), body)

    def close_session(self, session_id, db_name, generation):
        token = self._session_token(session_id, db_name, generation)
        return self._call("DELETE", f"/v1/sessions/{session_id}", token)

    def _exec_token(self, execution_id, db_name, generation):
        return issue(self._key, ttl=self._ttl, db_name=db_name, generation=generation, execution_id=execution_id)

    def _session_token(self, session_id, db_name, generation):
        return issue(self._key, ttl=self._ttl, db_name=db_name, generation=generation, session_id=session_id)

    def _call(self, method, path, token, body=None, wait=5.0):
        conn = http.client.HTTPConnection(self._host, self._port, timeout=CONNECT_TIMEOUT)
        try:
            conn.connect()
        except OSError as err:
            conn.close()
            raise RunnerUnavailable(sent=False) from err
        conn.sock.settimeout(wait + self._margin)
        headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
        try:
            conn.request(method, path, json.dumps(body) if body is not None else None, headers)
            resp = conn.getresponse()
            body = json.loads(resp.read() or b"{}")
            if not isinstance(body, dict):
                raise ValueError("reply is not an object")
            return Reply(resp.status, body)
        except (OSError, http.client.HTTPException, ValueError) as err:
            # после начала отправки исход неизвестен, в том числе при разборе ответа
            raise RunnerUnavailable(sent=True) from err
        finally:
            conn.close()


def client(kind):
    """Runner того кластера, где живёт среда этого вида."""
    if kind == CHECK:
        url, key = settings.CHECK_RUNNER_URL, settings.CHECK_RUNNER_CAPABILITY_KEY
    else:
        url, key = settings.RUNNER_URL, settings.RUNNER_CAPABILITY_KEY
    return RunnerClient(url, key.encode(), ttl=settings.EXECUTION["capability_ttl"])
