"""Общие вещи тестов SQLite-runner: сервер на свободном порту, capability, запросы по HTTP."""

import json
import os
import sqlite3
import threading
import time
import urllib.error
import urllib.request
from uuid import uuid4

import pytest

from edu_runner.capability import ADMIN_AUDIENCE, AUDIENCE, sign
from edu_runner.registry import Registry
from edu_runner.server import make_server
from edu_runner.sqlite.admin import Admin
from edu_runner.sqlite.executor import SqliteExecutor
from edu_runner.sqlite.store import Store

KEY = b"k" * 32
DB = "env_0123456789abcdef"
VERSION = sqlite3.sqlite_version
CEILINGS = {"timeout_ms": 2000, "max_rows": 50, "max_bytes": 50_000}
LIMITS = {"timeout_ms": 1000, "max_rows": 10, "max_bytes": 10_000}


class Service:
    def __init__(self, base, **over):
        self.root = str(base / "dbs")
        os.mkdir(self.root)
        self.registry = Registry(str(base / "registry.sqlite"))
        self.executor = SqliteExecutor(
            self.registry, self.root, VERSION, ceilings=over.pop("ceilings", CEILINGS), **over
        )
        self.store = Store(self.root)
        self.server = make_server(
            ("127.0.0.1", 0),
            KEY,
            self.registry,
            self.executor,
            engine="sqlite",
            version=VERSION,
            admin=Admin(self.store, self.executor),
        )
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def database(self, db=DB, generation=1, script="CREATE TABLE t (a, b); INSERT INTO t VALUES (1, 'x'), (2, NULL)"):
        folder = os.path.join(self.root, db)
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, f"g{generation}.db")
        conn = sqlite3.connect(path)
        conn.executescript(script)
        conn.commit()
        conn.close()
        return path

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.executor.close()


@pytest.fixture
def service(tmp_path):
    svc = Service(tmp_path)
    yield svc
    svc.close()


def cap(eid, db=DB, generation=1, ttl=30, key=KEY):
    claims = {"aud": AUDIENCE, "execution_id": eid, "db_name": db, "generation": generation}
    return sign({**claims, "expires_at": time.time() + ttl}, key)


def body(eid, **over):
    data = {
        "execution_id": eid,
        "db_name": DB,
        "generation": 1,
        "engine": "sqlite",
        "engine_version": VERSION,
        "mode": "statement",
        "sql": "SELECT 1",
        "limits": dict(LIMITS),
        "wait_ms": 3000,
    }
    return {**data, **over}


def call(url, method, path, token=None, data=None):
    req = urllib.request.Request(url + path, method=method, data=json.dumps(data).encode() if data else None)
    req.add_header("Content-Type", "application/json")
    if token is not None:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=15) as res:
            return res.status, json.loads(res.read())
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read() or b"null")


def execute(svc, sql, eid=None, db=DB, generation=1, **over):
    eid = eid or str(uuid4())
    token = cap(eid, db=db, generation=generation)
    return eid, call(
        svc.url, "POST", "/v1/executions", token, body(eid, sql=sql, db_name=db, generation=generation, **over)
    )


def admin_cap(op, ttl=30, key=KEY, **claims):
    return sign({"aud": ADMIN_AUDIENCE, "op": op, "expires_at": time.time() + ttl, **claims}, key)


def admin(svc, op, token_op=None, **fields):
    """Административный вызов; capability выдаётся ровно на переданные db_name, generation, snapshot."""
    bound = {k: fields[k] for k in ("db_name", "generation", "snapshot") if k in fields}
    token = admin_cap(token_op or op, **bound)
    return call(svc.url, "POST", "/v1/admin", token, {"op": op, **fields})
