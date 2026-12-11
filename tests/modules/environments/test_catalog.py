"""Список таблиц и столбцов базы среды для подсказок редактора."""

from uuid import uuid4

import psycopg
import pytest
from env_support import make_template, offering, student

from modules.environments import commands, provisioning, queries
from modules.environments.exceptions import NotFound
from modules.environments.models import Environment, EnvironmentGeneration
from modules.environments.provisioner import PostgresProvisioner
from modules.operations import worker
from modules.operations.models import Operation

pytestmark = pytest.mark.django_db

prov = PostgresProvisioner()
SCRIPT = """
CREATE TABLE orders (id int, total numeric);
CREATE SCHEMA shop;
CREATE TABLE shop."Items" (title text);
"""


@pytest.fixture(autouse=True)
def clean_cluster():
    def names():
        with prov.control() as conn:
            return {r[0] for r in conn.execute("SELECT datname FROM pg_database WHERE datname LIKE 'env\\_%'")}

    before = names()
    yield
    for name in names() - before:
        prov.drop(name)


def ensure(script=SCRIPT):
    user, who = student()
    ref = commands.ensure(who, user.uuid, offering(), "practice", uuid4(), make_template(script).uuid)
    return who, ref


def provision(ref):
    gen = EnvironmentGeneration.objects.get(environment__uuid=ref.uuid, number=ref.generation)
    worker.execute(Operation.objects.get(idempotency_key=f"provision:{gen.uuid}").uuid)


def tables(who, ref):
    return {table.name: table.columns for table in queries.catalog(who, ref.uuid)}


def test_owner_gets_tables_and_columns_of_the_built_database():
    who, ref = ensure()
    assert tables(who, ref) == {}

    provision(ref)

    assert tables(who, ref) == {"orders": ("id", "total"), "Items": ("title",)}


def test_another_student_gets_nothing():
    _, ref = ensure()
    provision(ref)
    _, stranger = student()

    with pytest.raises(NotFound):
        queries.catalog(stranger, ref.uuid)


def test_an_unread_catalog_does_not_keep_the_environment_closed(monkeypatch):
    def broken(name):
        raise psycopg.OperationalError("cluster restarted")

    monkeypatch.setattr(provisioning.provisioner, "catalog", broken)
    who, ref = ensure()

    provision(ref)

    assert Environment.objects.get(uuid=ref.uuid).status == "ready"
    assert tables(who, ref) == {}
