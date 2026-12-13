"""Список таблиц и столбцов базы среды для подсказок редактора."""

from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from django.db import DatabaseError
from env_support import make_template, offering, student

from modules.environments import commands, provisioning, queries
from modules.environments.exceptions import NotFound
from modules.environments.models import Environment, EnvironmentCatalog, EnvironmentGeneration
from modules.environments.provisioner import PostgresProvisioner, provisioner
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

    assert tables(who, ref) == {"orders": ("id", "total"), "shop.Items": ("title",)}


def test_same_table_name_in_two_schemas_stays_apart():
    who, ref = ensure("CREATE TABLE t (a int); CREATE SCHEMA s; CREATE TABLE s.t (b int);")

    provision(ref)

    assert tables(who, ref) == {"t": ("a",), "s.t": ("b",)}


def test_catalog_is_capped_by_column_count(monkeypatch):
    monkeypatch.setattr("modules.environments.provisioner.CATALOG_COLUMNS", 2)
    who, ref = ensure("CREATE TABLE t (a int, b int, c int);")

    provision(ref)

    assert tables(who, ref) == {"t": ("a", "b")}


def test_provisioning_twice_keeps_one_catalog():
    who, ref = ensure()

    provision(ref)
    provision(ref)

    assert EnvironmentCatalog.objects.count() == 1
    assert "orders" in tables(who, ref)


def test_another_student_gets_nothing():
    _, ref = ensure()
    provision(ref)
    _, stranger = student()

    with pytest.raises(NotFound):
        queries.catalog(stranger, ref.uuid)


def test_an_unread_catalog_does_not_keep_the_environment_closed(monkeypatch):
    def broken(name):
        raise psycopg.OperationalError("cluster restarted")

    monkeypatch.setattr(provisioner, "catalog", broken)
    who, ref = ensure()

    provision(ref)

    assert Environment.objects.get(uuid=ref.uuid).status == "ready"
    assert tables(who, ref) == {}


def test_any_failure_of_the_catalog_keeps_the_environment_open(monkeypatch):
    def broken(*args, **kwargs):
        raise DatabaseError("relation does not exist")

    monkeypatch.setattr(provisioning, "EnvironmentCatalog", SimpleNamespace(objects=SimpleNamespace(filter=broken)))
    who, ref = ensure()

    provision(ref)

    assert Environment.objects.get(uuid=ref.uuid).status == "ready"
    assert tables(who, ref) == {}
