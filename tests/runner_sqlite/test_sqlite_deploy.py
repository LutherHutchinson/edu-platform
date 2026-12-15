"""WORK-M1B-002, срез 2: конфигурация runner, схема запроса и compose, критерии R12, R13"""

import json
import os
import pathlib
import sqlite3

import pytest
import yaml

from edu_runner import config

ROOT = pathlib.Path(__file__).resolve().parents[2]
SCHEMA = ROOT / "docs/02-architecture/contracts/schemas/runner-request.schema.json"
COMPOSE = ROOT / "deploy/compose.yaml"
PG_ENV = {
    "LEARNING_DB_HOST": "db",
    "LEARNING_ROLE_KEY": "k",
    "LEARNING_RUNNER_PASSWORD": "p",
    "RUNNER_CAPABILITY_KEY": "c" * 32,
}


def test_postgres_is_the_default_engine():
    cfg = config.load(PG_ENV)

    assert cfg.engine == "postgresql" and cfg.cluster is not None


def test_sqlite_needs_no_cluster_but_needs_a_root():
    cfg = config.load({"RUNNER_ENGINE": "sqlite", "RUNNER_CAPABILITY_KEY": "c" * 32, "RUNNER_SQLITE_ROOT": "/data/dbs"})

    assert cfg.engine == "sqlite" and cfg.cluster is None and cfg.sqlite_root == "/data/dbs"


@pytest.mark.parametrize("env", [{"RUNNER_ENGINE": "sqlite"}, {"RUNNER_ENGINE": "mysql", "RUNNER_SQLITE_ROOT": "/x"}])
def test_a_wrong_engine_setup_does_not_start(env):
    if env["RUNNER_ENGINE"] == "sqlite":
        with pytest.raises(KeyError, match="RUNNER_SQLITE_ROOT"):
            config.load({"RUNNER_CAPABILITY_KEY": "c" * 32, **env})
    else:
        with pytest.raises(ValueError, match="mysql"):
            config.load({"RUNNER_CAPABILITY_KEY": "c" * 32, **env})


def test_the_request_schema_allows_both_engines_and_only_them():
    schema = json.loads(SCHEMA.read_text())

    assert schema["properties"]["engine"] == {"enum": ["postgresql", "sqlite"]}
    assert "const" not in schema["properties"]["engine"]


def test_the_schema_refuses_the_session_mode_for_sqlite():
    text = SCHEMA.read_text()

    assert '"sqlite"' in text and "session" in text
    rule = json.loads(text).get("allOf") or json.loads(text).get("if")
    assert rule, "для sqlite режим session должен быть запрещён в схеме"


def services():
    return yaml.safe_load(COMPOSE.read_text())["services"]


def test_the_sqlite_runner_is_isolated():
    svc = services()["runner-sqlite"]

    assert svc["read_only"] is True
    assert "no-new-privileges:true" in svc["security_opt"]
    assert svc["cap_drop"] == ["ALL"]
    assert list(svc["networks"]) == ["sqlite"]
    assert svc["environment"]["RUNNER_ENGINE"] == "sqlite"
    assert svc["mem_limit"] and svc["pids_limit"]
    assert not any("docker.sock" in str(v) for v in svc.get("volumes", []))


def test_the_sqlite_network_has_no_way_out_and_no_database():
    compose = yaml.safe_load(COMPOSE.read_text())

    assert compose["networks"]["sqlite"]["internal"] is True
    assert "depends_on" not in services()["runner-sqlite"]
    assert "LEARNING_DB_HOST" not in services()["runner-sqlite"]["environment"]


def test_the_sqlite_runner_has_its_own_gate_and_key():
    svcs = services()

    assert "runner-sqlite-gate" in svcs
    key = svcs["runner-sqlite"]["environment"]["RUNNER_CAPABILITY_KEY"]
    assert "SQLITE_RUNNER_CAPABILITY_KEY" in key


@pytest.mark.skipif(not os.environ.get("EDU_RUNNER_IMAGE"), reason="версия сверяется в образе runner")
def test_the_pinned_sqlite_version_is_the_one_of_the_image():
    from modules.environments.contracts import ENGINE_VERSIONS

    assert ENGINE_VERSIONS["sqlite"] == sqlite3.sqlite_version


def test_the_sqlite_instance_has_a_quota_ceiling_and_postgres_does_not():
    base = {"RUNNER_CAPABILITY_KEY": "c" * 32, "RUNNER_ENGINE": "sqlite", "RUNNER_SQLITE_ROOT": "/d"}

    assert config.load(base).ceilings["max_db_bytes"] == 100 * 1024 * 1024
    assert config.load({**base, "RUNNER_MAX_DB_BYTES": "5"}).ceilings["max_db_bytes"] == 5
    assert "max_db_bytes" not in config.load(PG_ENV).ceilings
