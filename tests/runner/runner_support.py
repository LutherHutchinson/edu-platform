import json
import time
import urllib.error
import urllib.request
from uuid import uuid4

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


LIMITS = {"timeout_ms": 5000, "max_rows": 1000, "max_bytes": 100000}


def run(url, env, sql, wait_ms=5000, limits=None, eid=None, generation=1):
    eid = eid or str(uuid4())
    token = cap(eid, db=env, generation=generation)
    res = post(url, eid, token, db_name=env, generation=generation, sql=sql, wait_ms=wait_ms, limits=limits or LIMITS)
    return eid, res


def poll(url, env, eid, until="running", tries=100):
    for _ in range(tries):
        status, data = get(url, eid, cap(eid, db=env))
        if data["status"] != until:
            return status, data
        time.sleep(0.1)
    raise AssertionError("execution did not finish")


def rows_of(prov, env, sql):
    with prov.control(env, user=env, password=_password(env)) as conn:
        return conn.execute(sql).fetchall()


def _password(env):
    from modules.environments.provisioner import role_password

    return role_password(env)


def session_cap(session_id, db=DB, generation=1, ttl=30):
    claims = {"aud": AUDIENCE, "session_id": session_id, "db_name": db, "generation": generation}
    return sign({**claims, "expires_at": time.time() + ttl}, KEY)


def open_session(url, env, sid=None, generation=1):
    sid = sid or str(uuid4())
    data = {"session_id": sid, "db_name": env, "generation": generation}
    return sid, call(url, "POST", "/v1/sessions", session_cap(sid, env, generation), data)


def close_session(url, env, sid, generation=1):
    return call(url, "DELETE", f"/v1/sessions/{sid}", session_cap(sid, env, generation))


def in_session(url, env, sid, sql, wait_ms=5000, limits=None, generation=1):
    eid = str(uuid4())
    res = post(
        url,
        eid,
        cap(eid, db=env, generation=generation),
        db_name=env,
        generation=generation,
        sql=sql,
        mode="session",
        session_id=sid,
        wait_ms=wait_ms,
        limits=limits or LIMITS,
    )
    return eid, res
