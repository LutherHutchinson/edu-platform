"""Кластер проверок на двух настоящих серверах PostgreSQL (WORK-M1A-025, срез 1)."""

import os
import secrets
import time
from datetime import UTC, datetime
from pathlib import Path

import psycopg
import pytest
import yaml
from check_support import INTERVAL, copy_after, fresh_copy, on_check
from django.conf import settings
from psycopg import sql

from modules.environments import check_cluster
from modules.environments.provisioner import PostgresProvisioner, role_password

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = "CREATE TABLE field (id int PRIMARY KEY, name text); INSERT INTO field VALUES (1, 'north');"
SERVICE_ROLES = {"postgres", "provisioner", "runner_control"}


@pytest.fixture
def env():
    prov = PostgresProvisioner()
    name = f"env_{secrets.token_hex(8)}"
    prov.create(name, SCRIPT)
    yield name
    prov.drop(name)


def connect(cfg, db, user, password, **kw):
    return psycopg.connect(
        dbname=db,
        user=user,
        password=password,
        host=cfg["HOST"],
        port=cfg["PORT"],
        connect_timeout=5,
        autocommit=True,
        **kw,
    )


def superuser():
    return connect(settings.LEARNING_DB, "postgres", "postgres", os.environ["POSTGRES_LEARNING_PASSWORD"])


def replicator(db, **kw):
    return connect(settings.LEARNING_DB, db, "replicator", os.environ["LEARNING_REPLICATION_PASSWORD"], **kw)


def test_requested_copy_contains_what_was_committed_before_its_start(env):
    moment = datetime.now(UTC)

    began = copy_after(moment)

    assert began <= datetime.now(UTC)
    assert on_check("SELECT 1 FROM pg_database WHERE datname = %s", [env])


def test_only_service_roles_keep_login_after_the_copy(env):
    fresh_copy()

    rows = on_check("SELECT rolname, rolcanlogin FROM pg_roles")

    assert (env, False) in rows
    assert {name for name, login in rows if login} == SERVICE_ROLES


def test_student_role_cannot_connect_to_the_check_cluster(env):
    fresh_copy()

    with connect(settings.LEARNING_DB, env, env, role_password(env)) as conn:
        assert conn.execute("SELECT name FROM field").fetchone() == ("north",)
    for db in (env, "postgres"):
        with pytest.raises(psycopg.OperationalError, match="not permitted to log in|no pg_hba.conf entry"):
            connect(settings.CHECK_DB, db, env, role_password(env)).close()


def test_student_runner_password_does_not_open_the_check_cluster():
    # пароли в копии те же, что в учебном кластере, а runner_control есть у студенческого runner
    password = os.environ["LEARNING_RUNNER_PASSWORD"]
    connect(settings.LEARNING_DB, "postgres", "runner_control", password).close()
    fresh_copy()

    with pytest.raises(psycopg.OperationalError, match="password authentication failed"):
        connect(settings.CHECK_DB, "postgres", "runner_control", password).close()


def test_check_runner_password_opens_only_the_check_cluster():
    password = os.environ["CHECK_RUNNER_PASSWORD"]
    fresh_copy()

    connect(settings.CHECK_DB, "postgres", "runner_control", password).close()
    with pytest.raises(psycopg.OperationalError, match="password authentication failed"):
        connect(settings.LEARNING_DB, "postgres", "runner_control", password).close()


def test_check_cluster_gives_no_replication(env):
    fresh_copy()

    with pytest.raises(psycopg.OperationalError, match="no pg_hba.conf entry"):
        password = os.environ["LEARNING_REPLICATION_PASSWORD"]
        connect(settings.CHECK_DB, "postgres", "replicator", password, replication="true").close()


def test_replication_role_serves_replication_only(env):
    with replicator("postgres", replication="true") as conn:
        assert conn.execute("IDENTIFY_SYSTEM").fetchone()
    with superuser() as conn:
        flags = conn.execute(
            "SELECT rolsuper, rolcreatedb, rolcreaterole, rolbypassrls, rolreplication FROM pg_roles "
            "WHERE rolname = 'replicator'"
        ).fetchone()
        members = conn.execute(
            "SELECT 1 FROM pg_auth_members WHERE member = 'replicator'::regrole OR roleid = 'replicator'::regrole"
        ).fetchall()
    assert flags == (False, False, False, False, True)
    assert not members
    for db in ("postgres", "template1", env, "replicator"):
        with pytest.raises(psycopg.OperationalError, match="pg_hba.conf"):
            replicator(db).close()


def test_student_role_cannot_replicate_the_learning_cluster(env):
    with pytest.raises(psycopg.OperationalError, match="pg_hba.conf"):
        connect(settings.LEARNING_DB, "postgres", env, role_password(env), replication="true").close()


def test_copy_is_not_replaced_without_a_request():
    began = fresh_copy()

    time.sleep(INTERVAL + 3)

    assert check_cluster.copy_started_at() == began


def take_shared(conn):
    return conn.execute("SELECT pg_try_advisory_lock_shared(%s)", [check_cluster.SWAP_LOCK]).fetchone()[0]


def test_copy_is_not_replaced_while_a_check_holds_it():
    began = fresh_copy()

    with check_cluster.control() as check:
        assert take_shared(check)
        check_cluster.request_copy()
        time.sleep(INTERVAL + 5)

        assert check_cluster.copy_started_at() == began
        # подмена ждёт, и новые проверки не встают перед ней
        with check_cluster.control() as late:
            assert not take_shared(late)

    assert copy_after(began) > began


def test_copies_are_separated_by_the_minimal_interval():
    first = fresh_copy()

    second = copy_after(first)

    # интервал сценарий считает в целых секундах
    assert (second - first).total_seconds() >= INTERVAL - 1


def test_failed_copy_keeps_the_previous_one():
    began = fresh_copy()
    name = sql.Identifier(f"probe_{secrets.token_hex(8)}")
    with superuser() as conn:
        conn.execute("ALTER ROLE replicator NOLOGIN")
        try:
            conn.execute(sql.SQL("CREATE DATABASE {}").format(name))
            check_cluster.request_copy()
            time.sleep(INTERVAL + 3)
            assert check_cluster.copy_started_at() == began
        finally:
            conn.execute("ALTER ROLE replicator LOGIN")
    try:
        copy_after(began)
    finally:
        with superuser() as conn:
            conn.execute(sql.SQL("DROP DATABASE IF EXISTS {}").format(name))


def test_compose_keeps_the_check_cluster_away_from_the_student_runner():
    services = yaml.safe_load((ROOT / "deploy" / "compose.yaml").read_text())["services"]
    check, learning, runner = services["check-db"], services["learning-db"], services["runner"]

    assert check["image"] == learning["image"]
    assert not set(check["networks"]) & set(runner["networks"])
    assert set(check["networks"]) & set(learning["networks"])
    assert all(port.startswith("127.0.0.1:") for port in check["ports"])


def test_compose_gives_the_check_runner_the_check_cluster_only():
    compose = yaml.safe_load((ROOT / "deploy" / "compose.yaml").read_text())
    services = compose["services"]
    check_runner, gate = services["check-runner"], services["check-runner-gate"]

    assert check_runner["build"] == services["runner"]["build"]
    assert list(check_runner["networks"]) == ["checking"]
    assert compose["networks"]["checking"] == {"internal": True}
    assert check_runner["environment"]["LEARNING_DB_HOST"] == "check-db"
    for key in ("LEARNING_RUNNER_PASSWORD", "RUNNER_CAPABILITY_KEY"):
        assert check_runner["environment"][key] != services["runner"]["environment"][key]
    for name in ("runner", "runner-gate"):
        assert "checking" not in services[name]["networks"]
    assert all(port.startswith("127.0.0.1:") for port in gate["ports"])
