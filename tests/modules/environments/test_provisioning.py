"""Провижининг и сверка на настоящем учебном кластере; воркер вызывается напрямую, без брокера."""

from uuid import uuid4

import psycopg
import pytest
from django.conf import settings
from env_support import make_template, offering, student

from modules.environments import commands, provisioning, queries
from modules.environments.models import Environment, EnvironmentGeneration
from modules.environments.provisioner import PostgresProvisioner, role_password
from modules.operations import worker
from modules.operations.contracts import MAX_DELIVERIES
from modules.operations.models import Operation

pytestmark = pytest.mark.django_db

prov = PostgresProvisioner()


@pytest.fixture(autouse=True)
def clean_cluster():
    """Кластер общий для прогонов: базы, созданные тестом, удаляются после него."""

    def names():
        with prov.control() as conn:
            return {r[0] for r in conn.execute("SELECT datname FROM pg_database WHERE datname LIKE 'env\\_%'")}

    before = names()
    yield
    for name in names() - before:
        prov.drop(name)


def op_for(kind, key):
    return Operation.objects.get(kind=kind, idempotency_key=key)


def provision_op(ref):
    gen = EnvironmentGeneration.objects.get(environment__uuid=ref.uuid, number=ref.generation)
    return op_for("environments.provision", f"provision:{gen.uuid}")


def uuid_of(ref, number):
    return EnvironmentGeneration.objects.get(environment__uuid=ref.uuid, number=number).uuid


def db_of(ref, number=None):
    return EnvironmentGeneration.objects.get(environment__uuid=ref.uuid, number=number or ref.generation).db_name


def make_ready(script="CREATE TABLE field (id int);"):
    user, who = student()
    ref = commands.ensure(who, user.uuid, offering(), "practice", uuid4(), make_template(script).uuid)
    worker.execute(provision_op(ref).uuid)
    return user, who, queries.get(who, ref.uuid)


def connect_as(name):
    cfg = settings.LEARNING_DB
    return psycopg.connect(
        dbname=name, user=name, password=role_password(name), host=cfg["HOST"], port=cfg["PORT"], connect_timeout=5
    )


# F-ENV-01
def test_provisioning_builds_the_database_and_opens_the_environment():
    _, _, ref = make_ready("CREATE TABLE field (id int); INSERT INTO field VALUES (7);")

    assert (ref.status, ref.generation) == ("ready", 1)
    name = db_of(ref)
    assert prov.ready(name)
    with connect_as(name) as conn:
        assert conn.execute("SELECT id FROM field").fetchone() == (7,)
    assert Operation.objects.get(kind="environments.provision").status == "succeeded"


def test_environment_is_not_ready_until_provisioning_ends():
    user, who = student()

    ref = commands.ensure(who, user.uuid, offering(), "practice", uuid4(), make_template().uuid)

    assert ref.status == "provisioning"
    assert prov.ready(db_of(ref)) is False


# F-ENV-09
def test_transient_failure_keeps_the_environment_closed_and_retry_builds_one_database(monkeypatch):
    user, who = student()
    ref = commands.ensure(who, user.uuid, offering(), "practice", uuid4(), make_template().uuid)
    op = provision_op(ref)
    real = provisioning.provisioner.create
    calls = []

    def flaky(name, script):
        calls.append(name)
        if len(calls) == 1:
            raise psycopg.OperationalError("cluster restarted")
        return real(name, script)

    monkeypatch.setattr(provisioning.provisioner, "create", flaky)

    worker.execute(op.uuid)
    assert queries.get(who, ref.uuid).status == "provisioning"
    assert Operation.objects.get(uuid=op.uuid).status == "unknown"
    worker.sweep()
    assert Operation.objects.get(uuid=op.uuid).status == "queued"
    worker.execute(op.uuid)

    assert queries.get(who, ref.uuid).status == "ready"
    assert set(calls) == {db_of(ref)} and len(calls) == 2
    assert Environment.objects.get().generations.count() == 1


def test_permanent_failure_marks_the_environment_failed_after_the_attempt_limit():
    user, who = student()
    ref = commands.ensure(who, user.uuid, offering(), "practice", uuid4(), make_template("CREATE TABLE broken (").uuid)
    op = provision_op(ref)

    for _ in range(provisioning.MAX_ATTEMPTS):
        worker.execute(op.uuid)
        worker.sweep()

    assert Operation.objects.get(uuid=op.uuid).status == "failed"
    assert queries.get(who, ref.uuid).status == "failed"
    assert prov.ready(db_of(ref)) is False


def test_crash_after_the_build_is_reconciled_without_rebuilding(monkeypatch):
    user, who = student()
    ref = commands.ensure(who, user.uuid, offering(), "practice", uuid4(), make_template().uuid)
    op = provision_op(ref)
    builds = []
    real = provisioning.provisioner.create
    monkeypatch.setattr(provisioning.provisioner, "create", lambda n, s: builds.append(n) or real(n, s))
    monkeypatch.setattr(provisioning, "_open", lambda gen: (_ for _ in ()).throw(RuntimeError("worker lost")))

    worker.execute(op.uuid)
    monkeypatch.undo()
    worker.sweep()

    assert Operation.objects.get(uuid=op.uuid).status == "succeeded"
    assert queries.get(who, ref.uuid).status == "ready"
    assert len(builds) == 1


def test_stale_generation_is_dropped_and_does_not_open_the_environment():
    user, who, ref = make_ready()
    old_name = db_of(ref)
    commands.reset(who, ref.uuid, 1, "template")
    old_ref = operations_ref(uuid_of(ref, 1))

    provisioning.provision(old_ref)

    env = queries.get(who, ref.uuid)
    assert (env.status, env.generation) == ("resetting", 2)
    assert prov.ready(old_name) is False


def operations_ref(generation_uuid):
    return Operation.objects.get(kind="environments.provision", idempotency_key=f"provision:{generation_uuid}").to_ref()


# F-ENV-05
def test_reset_builds_the_new_generation_and_drops_the_old_one():
    _, who, ref = make_ready("CREATE TABLE field (id int); INSERT INTO field VALUES (1);")
    old = db_of(ref)
    with connect_as(old) as conn:
        conn.execute("INSERT INTO field VALUES (2)")
        conn.commit()

    new_ref = commands.reset(who, ref.uuid, 1, "template")
    worker.execute(provision_op(new_ref).uuid)
    worker.execute(op_for("environments.drop", f"drop:{uuid_of(ref, 1)}").uuid)

    done = queries.get(who, ref.uuid)
    assert (done.uuid, done.status, done.generation) == (ref.uuid, "ready", 2)
    assert prov.ready(old) is False
    with connect_as(db_of(done)) as conn:
        assert conn.execute("SELECT count(*) FROM field").fetchone() == (1,)


def test_drop_twice_and_reconcile_of_a_dropped_database():
    _, who, ref = make_ready()
    old = db_of(ref)
    commands.reset(who, ref.uuid, 1, "template")
    drop = op_for("environments.drop", f"drop:{uuid_of(ref, 1)}")

    worker.execute(drop.uuid)
    Operation.objects.filter(uuid=drop.uuid).update(status="unknown")
    worker.sweep()

    assert Operation.objects.get(uuid=drop.uuid).status == "succeeded"
    assert prov.ready(old) is False


def test_provisioning_again_on_a_ready_environment_keeps_the_data():
    _, _, ref = make_ready("CREATE TABLE field (id int);")
    name = db_of(ref)
    with connect_as(name) as conn:
        conn.execute("INSERT INTO field VALUES (42)")
        conn.commit()
    ready_ref = provision_op(ref).to_ref()

    result = provisioning.provision(ready_ref)

    assert result == "ready"
    with connect_as(name) as conn:
        assert conn.execute("SELECT id FROM field").fetchone() == (42,)


@pytest.mark.parametrize("error", [ValueError("bad"), RuntimeError("boom"), psycopg.OperationalError("down")])
def test_any_error_counts_towards_the_attempt_limit(monkeypatch, error):
    user, who = student()
    ref = commands.ensure(who, user.uuid, offering(), "practice", uuid4(), make_template().uuid)
    op = provision_op(ref)

    def broken(name, script):
        raise error

    monkeypatch.setattr(provisioning.provisioner, "create", broken)

    for _ in range(provisioning.MAX_ATTEMPTS):
        worker.execute(op.uuid)
        worker.sweep()

    assert Operation.objects.get(uuid=op.uuid).status == "failed"
    assert queries.get(who, ref.uuid).status == "failed"


def test_operations_hold_no_database_names():
    _, who, ref = make_ready()
    commands.reset(who, ref.uuid, 1, "template")
    names = [g.db_name for g in EnvironmentGeneration.objects.all()]

    text = " ".join(f"{o.idempotency_key} {o.result_ref} {o.error_code} {o.to_ref()}" for o in Operation.objects.all())

    assert not any(name in text for name in names)


def test_worker_error_path_keeps_names_and_messages_out_of_the_log(monkeypatch, caplog):
    user, who = student()
    ref = commands.ensure(who, user.uuid, offering(), "practice", uuid4(), make_template().uuid)
    name = db_of(ref)

    def broken(db, script):
        raise psycopg.OperationalError(f"cannot build {db} from CREATE TABLE secret")

    monkeypatch.setattr(provisioning.provisioner, "create", broken)

    with caplog.at_level("DEBUG"):
        worker.execute(provision_op(ref).uuid)

    assert name not in caplog.text and "CREATE TABLE secret" not in caplog.text


def test_generation_role_must_match_the_database_name():
    from django.db import IntegrityError, transaction

    user, who = student()
    ref = commands.ensure(who, user.uuid, offering(), "practice", uuid4(), make_template().uuid)

    with pytest.raises(IntegrityError), transaction.atomic():
        EnvironmentGeneration.objects.filter(environment__uuid=ref.uuid).update(db_role="env_0000000000000000")


def test_provisioning_that_keeps_killing_the_worker_marks_the_environment_failed(monkeypatch):
    user, who = student()
    ref = commands.ensure(who, user.uuid, offering(), "practice", uuid4(), make_template().uuid)
    op = provision_op(ref)
    Operation.objects.filter(uuid=op.uuid).update(attempts=MAX_DELIVERIES)
    monkeypatch.setattr(commands.provisioner, "create", lambda *a: pytest.fail("no more builds"))

    worker.execute(op.uuid)

    assert Operation.objects.get(uuid=op.uuid).error_code == "provision_failed"
    assert queries.get(who, ref.uuid).status == "failed"
