"""WORK-M1B-002, срез 2: находки независимого ревью"""

import os
import threading
from uuid import uuid4

import pytest
import yaml
from sqlite_server_support import CEILINGS, DB, KEY, VERSION, body, call, cap, execute, service  # noqa: F401

from edu_runner.registry import Registry
from edu_runner.server import make_server
from edu_runner.sqlite import executor as sqlite_executor
from edu_runner.sqlite.executor import SqliteExecutor

COMPOSE = os.path.join(os.path.dirname(__file__), "../../deploy/compose.yaml")
ENDLESS = "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM c) SELECT count(*) FROM c"


def test_the_gate_upstream_name_points_at_the_runner_not_at_the_gate():
    services = yaml.safe_load(open(COMPOSE))["services"]

    def aliases(name):
        nets = services[name]["networks"]
        return nets.get("sqlite", {}).get("aliases", []) if isinstance(nets, dict) else []

    assert aliases("runner-sqlite") == ["runner"]
    assert aliases("runner-sqlite-gate") == []


def test_a_failure_to_start_the_process_is_an_infra_error_not_unknown(service, monkeypatch):  # noqa: F811
    service.database()

    def refuse(*args, **kwargs):
        raise BlockingIOError("cannot fork")

    monkeypatch.setattr(sqlite_executor, "Job", refuse)

    _, (_, reply) = execute(service, "SELECT 1")

    assert reply["status"] == "infra_error" and reply["error"]["code"] == "spawn_failed", reply


def test_a_failure_to_start_the_thread_frees_the_slot_and_the_registry(service, monkeypatch):  # noqa: F811
    service.database()
    real = threading.Thread.start

    def refuse(self):
        if self.name.startswith("Thread-") and self._target == service.executor._run:
            raise RuntimeError("can't start new thread")
        return real(self)

    monkeypatch.setattr(threading.Thread, "start", refuse)
    eid = str(uuid4())

    status, reply = call(service.url, "POST", "/v1/executions", cap(eid), body(eid))

    assert status == 429, reply
    assert service.registry.find(eid) is None
    assert service.executor._runs == {}


def test_the_quota_is_clamped_by_a_ceiling_too(tmp_path):
    svc_registry = Registry(str(tmp_path / "r.sqlite"))
    ceilings = {**CEILINGS, "max_db_bytes": 1000}
    executor = SqliteExecutor(svc_registry, str(tmp_path), VERSION, ceilings)
    req = body(
        str(uuid4()), limits={"timeout_ms": 10**12, "max_rows": 10**9, "max_bytes": 10**9, "max_db_bytes": 10**15}
    )
    seen = {}

    def fake(run, root):
        seen.update(run.req["limits"])
        return {"status": "ok", "columns": [], "rows": []}

    sqlite_executor.run_job, original = fake, sqlite_executor.run_job
    try:
        svc_registry.reserve(req["execution_id"], (DB, 1))
        executor.start(req)
        executor.wait(req["execution_id"], 3000)
    finally:
        sqlite_executor.run_job = original

    assert seen == {"timeout_ms": 2000, "max_rows": 50, "max_bytes": 50_000, "max_db_bytes": 1000}


class StubExecutor:
    sessions = None

    def start(self, req):
        raise AssertionError("must not start")


@pytest.fixture
def pg_server(tmp_path):
    registry = Registry(str(tmp_path / "pg.sqlite"))
    server = make_server(("127.0.0.1", 0), KEY, registry, StubExecutor(), engine="postgresql", version="18")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield registry, f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


@pytest.mark.parametrize(("engine", "version"), [("sqlite", VERSION), ("postgresql", "17"), ("postgresql", "")])
def test_the_postgres_runner_refuses_a_foreign_engine_or_version(pg_server, engine, version):
    registry, url = pg_server
    eid = str(uuid4())

    status, reply = call(url, "POST", "/v1/executions", cap(eid), body(eid, engine=engine, engine_version=version))

    assert (status, reply) == (409, {"error": "engine_mismatch"})
    assert registry.find(eid) is None


@pytest.mark.parametrize(("engine", "version"), [("postgresql", "18"), ("sqlite", "3.0.0")])
def test_a_replay_with_another_engine_is_refused_and_does_not_rerun(service, engine, version):  # noqa: F811
    service.database()
    eid, (_, first) = execute(service, "INSERT INTO t VALUES (7, 'q')")

    status, reply = call(
        service.url, "POST", "/v1/executions", cap(eid), body(eid, engine=engine, engine_version=version)
    )
    _, (_, count) = execute(service, "SELECT count(*) FROM t WHERE a = 7")

    assert first["status"] == "succeeded"
    assert (status, reply) == (409, {"error": "engine_mismatch"})
    assert count["rows"] == [[1]]


def test_a_blob_and_infinity_survive_as_json(service):  # noqa: F811
    service.database()

    _, (_, reply) = execute(service, "SELECT x'00ff', 9e999, -9e999")

    assert reply["status"] == "succeeded"
    assert reply["rows"] == [[{"blob_hex": "00ff"}, "inf", "-inf"]]
