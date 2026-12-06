"""Сквозная проверка на настоящих PostgreSQL, учебном кластере, Redis и Celery-воркере."""

from contextlib import contextmanager
from time import monotonic, sleep
from uuid import uuid4

import psycopg
import pytest
from celery.contrib.testing.worker import start_worker
from concurrency import together
from django.conf import settings
from env_support import make_template, offering, student

from config.celery import app
from modules.environments import commands, provisioning, queries
from modules.environments.models import EnvironmentGeneration
from modules.environments.provisioner import PostgresProvisioner, role_password
from modules.operations import worker

pytestmark = pytest.mark.usefixtures("committed")

prov = PostgresProvisioner()


@pytest.fixture(autouse=True)
def clean():
    app.control.purge()
    with prov.control() as conn:
        before = {r[0] for r in conn.execute("SELECT datname FROM pg_database WHERE datname LIKE 'env\\_%'")}
    yield
    app.control.purge()
    with prov.control() as conn:
        after = {r[0] for r in conn.execute("SELECT datname FROM pg_database WHERE datname LIKE 'env\\_%'")}
    for name in after - before:
        prov.drop(name)


@contextmanager
def running_worker():
    with start_worker(app, perform_ping_check=False, loglevel="WARNING"):
        yield


def wait_ready(who, env_uuid, generation, timeout=30):
    end = monotonic() + timeout
    while monotonic() < end:
        # в рабочей системе это делает celery beat
        worker.sweep()
        ref = queries.get(who, env_uuid)
        if (ref.status, ref.generation) == ("ready", generation):
            return ref
        sleep(0.2)
    raise AssertionError(f"environment is {queries.get(who, env_uuid)}")


def wait_gone(name, timeout=30):
    end = monotonic() + timeout
    while monotonic() < end:
        worker.sweep()
        with prov.control() as conn:
            if not conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", [name]).fetchone():
                return
        sleep(0.2)
    raise AssertionError(f"{name} still exists")


def test_first_open_and_reset_go_through_the_real_worker():
    user, who = student()
    tpl = make_template("CREATE TABLE field (id int); INSERT INTO field VALUES (1);")

    with running_worker():
        ref = commands.ensure(who, user.uuid, offering(), "practice", uuid4(), tpl.uuid)
        wait_ready(who, ref.uuid, 1)
        first = EnvironmentGeneration.objects.get(number=1).db_name
        cfg = settings.LEARNING_DB
        with psycopg.connect(
            dbname=first, user=first, password=role_password(first), host=cfg["HOST"], port=cfg["PORT"]
        ) as conn:
            assert conn.execute("SELECT count(*) FROM field").fetchone() == (1,)

        commands.reset(who, ref.uuid, 1, "template")
        wait_ready(who, ref.uuid, 2)
        wait_gone(first)

    assert prov.ready(EnvironmentGeneration.objects.get(number=2).db_name)


def test_two_workers_taking_one_operation_build_the_database_once(monkeypatch):
    from modules.operations.models import Operation

    user, who = student()
    ref = commands.ensure(who, user.uuid, offering(), "practice", uuid4(), make_template().uuid)
    op = Operation.objects.get(kind="environments.provision")
    real = provisioning.provisioner.create
    builds = []

    def slow(name, script):
        builds.append(name)
        sleep(0.5)
        return real(name, script)

    monkeypatch.setattr(provisioning.provisioner, "create", slow)

    together(lambda: worker.execute(op.uuid), 2)

    assert len(builds) == 1
    assert queries.get(who, ref.uuid).status == "ready"
