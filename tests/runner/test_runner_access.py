import json
import threading
import time
import urllib.error
import urllib.request
from uuid import uuid4

import pytest

from edu_runner.capability import AUDIENCE, sign
from edu_runner.registry import Registry
from edu_runner.server import make_server

KEY = b"k" * 32
DB = "env_0123456789abcdef"


class Calls:
    """Исполнитель на границе: сам SQL здесь не исполняется, проверяется только допуск."""

    def __init__(self):
        self.ids = []

    def __call__(self, request):
        self.ids.append(request["execution_id"])
        return "running"


@pytest.fixture
def calls():
    return Calls()


@pytest.fixture
def registry_path(tmp_path):
    return tmp_path / "registry.sqlite"


@pytest.fixture
def serve(registry_path, calls):
    servers = []

    def start():
        server = make_server(("127.0.0.1", 0), KEY, Registry(registry_path), calls)
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        servers.append(server)
        return f"http://127.0.0.1:{server.server_port}"

    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


@pytest.fixture
def url(serve):
    return serve()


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
        with urllib.request.urlopen(req, timeout=5) as res:
            return res.status, json.loads(res.read())
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read() or b"null")


def post(url, eid, token, **over):
    return call(url, "POST", "/v1/executions", token, body(eid, **over))


# F-RUN-06
@pytest.mark.parametrize(
    "token",
    [
        None,
        "garbage",
        cap("x", ttl=-1),
        cap("x", key=b"z" * 32),
        cap("x", aud="other"),
    ],
)
def test_bad_capability_gets_one_answer(url, calls, token):
    eid = str(uuid4())
    first = post(url, eid, token)
    second = call(url, "GET", f"/v1/executions/{eid}", token)

    assert first[0] == second[0] == 401
    assert first[1] == second[1] == {"error": "invalid_capability"}
    assert calls.ids == []


@pytest.mark.parametrize(
    "over",
    [{"db_name": "env_fedcba9876543210"}, {"generation": 2}],
)
def test_capability_must_match_the_body(url, calls, over):
    eid = str(uuid4())

    status, data = post(url, eid, cap(eid), **over)

    assert (status, data) == (403, {"error": "capability_mismatch"})
    assert calls.ids == []


def test_capability_for_another_execution_is_refused(url, calls):
    status, data = post(url, str(uuid4()), cap(str(uuid4())))

    assert (status, data) == (403, {"error": "capability_mismatch"})
    assert calls.ids == []


# F-RUN-12
def test_other_binding_of_a_known_execution_is_refused(url, calls):
    eid = str(uuid4())
    assert post(url, eid, cap(eid))[0] == 202

    other_db = post(url, eid, cap(eid, db="env_fedcba9876543210"), db_name="env_fedcba9876543210")
    other_gen = post(url, eid, cap(eid, generation=2), generation=2)

    assert other_db == other_gen == (409, {"error": "binding_conflict"})
    assert calls.ids == [eid]


# F-RUN-07
def test_foreign_and_unknown_executions_look_the_same(url):
    eid = str(uuid4())
    post(url, eid, cap(eid))

    foreign = call(url, "GET", f"/v1/executions/{eid}", cap(eid, generation=2))
    other_db = call(url, "GET", f"/v1/executions/{eid}", cap(eid, db="env_fedcba9876543210"))
    unknown_id = str(uuid4())
    unknown = call(url, "GET", f"/v1/executions/{unknown_id}", cap(unknown_id))
    mixed = call(url, "GET", f"/v1/executions/{eid}", cap(unknown_id))

    assert foreign == other_db == unknown == mixed == (404, {"error": "not_found"})


def test_known_execution_is_read_with_its_own_binding(url):
    eid = str(uuid4())
    post(url, eid, cap(eid))

    status, data = call(url, "GET", f"/v1/executions/{eid}", cap(eid))

    assert status == 200
    assert data == {"execution_id": eid, "status": "running"}


def test_repeated_post_returns_state_and_does_not_execute(url, calls):
    eid = str(uuid4())

    first = post(url, eid, cap(eid))
    second = post(url, eid, cap(eid))

    assert first[0] == 202
    assert second == (202, {"execution_id": eid, "status": "running"})
    assert calls.ids == [eid]


def test_binding_survives_restart(serve, registry_path, calls):
    eid = str(uuid4())
    first = serve()
    post(first, eid, cap(eid))

    second = serve()
    other = post(second, eid, cap(eid, generation=2), generation=2)

    assert other == (409, {"error": "binding_conflict"})
    assert calls.ids == [eid]


@pytest.mark.parametrize(
    "over",
    [
        {"db_name": "postgres"},
        {"db_name": "env_0123456789ABCDEF"},
        {"generation": 0},
        {"engine": "sqlite"},
        {"mode": "other"},
        {"sql": ""},
        {"mode": "session"},
        {"limits": {"timeout_ms": 0, "max_rows": 10, "max_bytes": 1000}},
        {"limits": {"timeout_ms": 1, "max_rows": 10}},
        {"wait_ms": -1},
        {"extra": 1},
    ],
)
def test_invalid_body_is_refused(url, calls, over):
    eid = str(uuid4())
    claims = {"db": over["db_name"]} if "db_name" in over else {}
    claims.update({"generation": over["generation"]} if "generation" in over else {})

    status, data = post(url, eid, cap(eid, **claims), **over)

    assert (status, data) == (400, {"error": "invalid_request"})
    assert calls.ids == []


def test_oversized_body_is_refused(url, calls):
    eid = str(uuid4())

    status, _ = post(url, eid, cap(eid), sql="x" * 2_000_000)

    assert status == 413
    assert calls.ids == []


def test_unknown_path_is_not_found(url):
    assert call(url, "GET", "/v1/other")[0] == 404
    assert call(url, "GET", "/v1/executions/not-a-uuid", cap("x"))[0] == 404
