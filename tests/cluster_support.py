"""Готовые среды на настоящем учебном кластере; воркер вызывается напрямую, без брокера."""

import contextlib
import os
import secrets
import socket
import threading
import time
from uuid import uuid4

import psycopg
import pytest
from check_support import ensure_copied
from django.conf import settings
from django.db import connection
from env_support import make_template, offering, student
from people import actor, make_user

from modules.environments import commands, queries
from modules.environments.contracts import CHECK
from modules.environments.models import EnvironmentGeneration
from modules.environments.provisioner import check_provisioner, provisioner, role_password
from modules.operations import worker
from modules.operations.models import Operation

prov = provisioner
SCRIPT = "CREATE TABLE field (id int PRIMARY KEY, name text); INSERT INTO field VALUES (1, 'one');"


def home(db):
    """Провижинер кластера, в котором живёт база этой среды."""
    rows = EnvironmentGeneration.objects.filter(db_name=db).values_list("environment__workspace__kind", flat=True)
    return check_provisioner if rows.first() == CHECK else prov


def _names(cluster=prov):
    with cluster.control() as conn:
        return {r[0] for r in conn.execute("SELECT datname FROM pg_database WHERE datname ~ '^(env|snap)_'")}


@pytest.fixture
def clean_cluster():
    """Кластер общий для прогонов: базы и роли, созданные тестом, удаляются после него, замороженные тоже."""
    before = _names()
    yield
    with prov.control() as conn:
        created = _names() - before
        for name in created:
            # FORCE не может остановить служебный процесс (например autovacuum): повтор внутри
            prov._drop_database(conn, name)
        # роли удаляются после баз: держатель снимка и роль среды владеют чужими базами, пока те живы
        for name in created:
            role = name.removesuffix("_frz")
            conn.execute(psycopg.sql.SQL("DROP ROLE IF EXISTS {}").format(psycopg.sql.Identifier(role)))


def make_ready(script=SCRIPT):
    user, who = student()
    ref = commands.ensure(who, user.uuid, offering(), "practice", uuid4(), make_template(script).uuid)
    gen = EnvironmentGeneration.objects.get(environment__uuid=ref.uuid, number=ref.generation)
    worker.execute(Operation.objects.get(kind="environments.provision", idempotency_key=f"provision:{gen.uuid}").uuid)
    return user, who, queries.get(who, ref.uuid)


def run_provision(ref, number):
    """Провижининг поколения операцией, как это делает воркер."""
    gen = EnvironmentGeneration.objects.get(environment__uuid=ref.uuid, number=number)
    if ref.kind == CHECK:
        ensure_copied(gen.restored_from.db_name)
    worker.execute(Operation.objects.get(kind="environments.provision", idempotency_key=f"provision:{gen.uuid}").uuid)


def db_of(ref, number=None):
    return EnvironmentGeneration.objects.get(environment__uuid=ref.uuid, number=number or ref.generation).db_name


def connect_as(name, password=None, db=None, **kw):
    cfg = settings.CHECK_DB if home(db or name) is check_provisioner else settings.LEARNING_DB
    return psycopg.connect(
        dbname=db or name,
        user=name,
        password=password or role_password(name),
        host=cfg["HOST"],
        port=cfg["PORT"],
        connect_timeout=5,
        **kw,
    )


def db_names(cluster=prov):
    return _names(cluster)


def make_teacher():
    return actor("teacher", user=make_user().uuid)


LARGE_RESULT = b"SELECT repeat('x', 100000) FROM generate_series(1, 2000)"


class Background:
    """Вызов в потоке: результат и ошибка забираются после wait."""

    def __init__(self, call):
        self.result = self.error = None
        self._thread = threading.Thread(target=self._run, args=(call,), daemon=True)
        self._thread.start()

    def _run(self, call):
        try:
            self.result = call()
        except BaseException as err:
            self.error = err
        finally:
            connection.close()

    def join(self, timeout):
        self._thread.join(timeout)

    def is_alive(self):
        return self._thread.is_alive()

    def wait(self, timeout=120):
        self._thread.join(timeout)
        assert not self._thread.is_alive(), "background call did not finish"
        return self


def backend_event(pid):
    with prov.control() as conn:
        return conn.execute("SELECT wait_event FROM pg_stat_activity WHERE pid = %s", [pid]).fetchone()


def disconnect(conn):
    """Рвёт сокет, чтобы поток, ждущий ответа, получил ошибку."""
    with contextlib.suppress(psycopg.Error, OSError):
        with socket.socket(fileno=os.dup(conn.fileno())) as sock:
            sock.shutdown(socket.SHUT_RDWR)


def _probe_drop():
    """Удаление пустой базы зависает, только если кто-то в кластере не принимает барьер."""
    name = psycopg.sql.Identifier(f"probe_{secrets.token_hex(8)}")
    with prov.control() as conn:
        conn.execute(psycopg.sql.SQL("CREATE DATABASE {}").format(name))

    def drop():
        # без наблюдателя: иначе он сам оборвёт застрявшего клиента, и проба не зависнет
        with prov.control(unblock=False) as conn:
            conn.execute(psycopg.sql.SQL("DROP DATABASE {}").format(name))

    return Background(drop)


def _stalled_probe(limit=90):
    # буферы между сервером и клиентом заполняются неравномерно, по ClientWrite этого не видно
    deadline = time.monotonic() + limit
    while time.monotonic() < deadline:
        time.sleep(2)
        probe = _probe_drop()
        probe.join(5)
        if probe.is_alive():
            return probe
    raise AssertionError("client did not stall the server")


@contextlib.contextmanager
def not_reading(conn):
    """Клиент отправил большой запрос и не читает ответ: backend застрял на ClientWrite."""
    pid = conn.info.backend_pid
    probe = None
    try:
        conn.pgconn.send_query(LARGE_RESULT)
        conn.pgconn.flush()
        probe = _stalled_probe()
        assert backend_event(pid) == ("ClientWrite",)
        yield conn
    finally:
        disconnect(conn)
        conn.close()
        if probe:
            probe.wait(60)
