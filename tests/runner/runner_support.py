import json
import time
import urllib.error
import urllib.request

from edu_runner.capability import AUDIENCE, sign

KEY = b"k" * 32
DB = "env_0123456789abcdef"


def cap(execution_id, db=DB, generation=1, ttl=30, key=KEY, aud=AUDIENCE):
    claims = {"aud": aud, "execution_id": execution_id, "db_name": db, "generation": generation}
    return sign({**claims, "expires_at": time.time() + ttl}, key)


def body(execution_id, **over):
    data = {
        "execution_id": execution_id,
        "db_name": DB,
        "generation": 1,
        "engine": "postgresql",
        "engine_version": "18",
        "mode": "statement",
        "sql": "SELECT 1",
        "limits": {"timeout_ms": 1000, "max_rows": 10, "max_bytes": 1000},
        "wait_ms": 0,
    }
    return {**data, **over}


def call(url, method, path, token=None, data=None):
    req = urllib.request.Request(url + path, method=method, data=json.dumps(data).encode() if data else None)
    req.add_header("Content-Type", "application/json")
    if token is not None:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=10) as res:
            return res.status, json.loads(res.read())
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read() or b"null")


def post(url, eid, token, **over):
    return call(url, "POST", "/v1/executions", token, body(eid, **over))


def get(url, eid, token):
    return call(url, "GET", f"/v1/executions/{eid}", token)
