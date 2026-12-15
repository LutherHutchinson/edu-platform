import base64
import hashlib
import hmac
import http.client
import json
import re
import time
from urllib.parse import urlsplit

SNAPSHOT_NAME = re.compile(r"snap_[0-9a-f]{16}")
AUDIENCE = "runner-admin"
TOKEN_TTL = 30
CONNECT_TIMEOUT = 3.0
READ_TIMEOUT = 30.0


class SqliteError(Exception):
    def __init__(self, code="error", message=""):
        super().__init__(code)
        self.code = code
        self.message = message


class SqliteUnavailable(SqliteError):
    """Runner не ответил или ответил не так, как положено: исход мутации неизвестен."""


class SqliteScriptError(SqliteError):
    """Скрипт шаблона не выполнился; message безопасен для автора шаблона."""


class SqliteTooLarge(SqliteError):
    pass


class SqliteFreezeFailed(SqliteError):
    pass


def _issue(key, op, claims):
    data = {"aud": AUDIENCE, "op": op, "expires_at": time.time() + TOKEN_TTL, **claims}
    body = base64.urlsafe_b64encode(json.dumps(data, sort_keys=True).encode())
    return f"{body.decode()}.{hmac.new(key, body, hashlib.sha256).hexdigest()}"


class SqliteCluster:
    """Файлы SQLite-сред на runner; интерфейс как у PostgresProvisioner, номер поколения задан при создании."""

    def __init__(self, url, key, generation, quota):
        parts = urlsplit(url)
        if parts.scheme != "http":
            raise ValueError("runner url must use plain http inside the private network")
        self._host, self._port = parts.hostname, parts.port or 80
        self._key = key
        self.generation = generation
        self._quota = quota

    def create(self, name, init_script):
        self._call(
            "create", db_name=name, generation=self.generation, init_script=init_script, max_db_bytes=self._quota
        )

    def ready(self, name):
        return self._call("ready", db_name=name, generation=self.generation)["ready"]

    exists = ready

    def size(self, name):
        return self._call("size", db_name=name, generation=self.generation)["size"]

    def catalog(self, name):
        return self._call("catalog", db_name=name, generation=self.generation)["tables"]

    def drop(self, name):
        """Снимок и база среды сносятся одним вызовом, как в PostgreSQL: вид определяет префикс имени."""
        if SNAPSHOT_NAME.fullmatch(name):
            self._call("drop_snapshot", snapshot=name)
        else:
            self._call("drop", db_name=name, generation=self.generation)

    def freeze(self, name):
        self._call("freeze", db_name=name, generation=self.generation)

    def unfreeze(self, name):
        self._call("unfreeze", db_name=name, generation=self.generation)

    def take(self, source, snap):
        reply = self._call("take", db_name=source, generation=self.generation, snapshot=snap, max_db_bytes=self._quota)
        return reply["size"]

    def restore(self, snap, name):
        self._call("restore", db_name=name, generation=self.generation, snapshot=snap, max_db_bytes=self._quota)

    def snapshot_leftovers(self):
        return set(self._call("leftovers")["names"])

    def terminate(self, name):
        """Срок скрипта держит сам runner."""

    def open_transaction(self, name):
        return False

    def has_source_access(self, name):
        return True

    def _call(self, op, **fields):
        token = _issue(self._key, op, {k: fields[k] for k in ("db_name", "generation", "snapshot") if k in fields})
        status, reply = self._post({"op": op, **fields}, token)
        if status == 200:
            return reply
        raise _refusal(status, reply)

    def _post(self, body, token):
        conn = http.client.HTTPConnection(self._host, self._port, timeout=CONNECT_TIMEOUT)
        try:
            conn.connect()
            conn.sock.settimeout(READ_TIMEOUT)
            headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
            conn.request("POST", "/v1/admin", json.dumps(body), headers)
            resp = conn.getresponse()
            data = json.loads(resp.read() or b"{}")
            if not isinstance(data, dict):
                raise ValueError("reply is not an object")
            return resp.status, data
        except (OSError, http.client.HTTPException, ValueError) as err:
            raise SqliteUnavailable("unavailable") from err
        finally:
            conn.close()


def _refusal(status, reply):
    code = reply.get("error") if isinstance(reply.get("error"), str) else "error"
    message = reply.get("message") if isinstance(reply.get("message"), str) else ""
    if status == 422 and code in ("script_failed", "limit"):
        return SqliteScriptError(code, message)
    if status == 422 and code == "too_large":
        return SqliteTooLarge(code)
    if status == 409 and code == "busy":
        return SqliteFreezeFailed(code)
    if status in (404, 409) and re.fullmatch(r"[a-z_]+", code):
        return SqliteError(code)
    return SqliteUnavailable(code)
