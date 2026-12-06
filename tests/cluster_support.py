"""Готовые среды на настоящем учебном кластере; воркер вызывается напрямую, без брокера."""

from uuid import uuid4

import psycopg
import pytest
from django.conf import settings
from env_support import make_template, offering, student
from people import actor, make_user

from modules.environments import commands, queries
from modules.environments.models import EnvironmentGeneration
from modules.environments.provisioner import PostgresProvisioner, role_password
from modules.operations import worker
from modules.operations.models import Operation

prov = PostgresProvisioner()
SCRIPT = "CREATE TABLE field (id int PRIMARY KEY, name text); INSERT INTO field VALUES (1, 'one');"


def _names():
    with prov.control() as conn:
        return {r[0] for r in conn.execute("SELECT datname FROM pg_database WHERE datname ~ '^(env|snap)_'")}


@pytest.fixture
def clean_cluster():
    """Кластер общий для прогонов: базы и роли, созданные тестом, удаляются после него, замороженные тоже."""
    before = _names()
    yield
    with prov.control() as conn:
        created = _names() - before
        for name in created:
            conn.execute(
                psycopg.sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(psycopg.sql.Identifier(name))
            )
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
    worker.execute(Operation.objects.get(kind="environments.provision", idempotency_key=f"provision:{gen.uuid}").uuid)


def db_of(ref, number=None):
    return EnvironmentGeneration.objects.get(environment__uuid=ref.uuid, number=number or ref.generation).db_name


def connect_as(name, password=None, db=None, **kw):
    cfg = settings.LEARNING_DB
    return psycopg.connect(
        dbname=db or name,
        user=name,
        password=password or role_password(name),
        host=cfg["HOST"],
        port=cfg["PORT"],
        connect_timeout=5,
        **kw,
    )


def db_names():
    return _names()


def make_teacher():
    return actor("teacher", user=make_user().uuid)
