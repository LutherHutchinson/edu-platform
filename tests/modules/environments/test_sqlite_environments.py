"""WORK-M1B-002, срез 3b: среды SQLite в Django на настоящем SQLite-runner, критерии P7-P10"""

import hashlib
import sqlite3
import threading
from uuid import uuid4

import pytest
from env_support import offering, student
from people import actor

from edu_runner.registry import Registry
from edu_runner.server import make_server
from edu_runner.sqlite.admin import Admin
from edu_runner.sqlite.executor import SqliteExecutor
from edu_runner.sqlite.store import Store
from modules.environments import commands, maintenance, queries
from modules.environments.contracts import ENGINE_VERSIONS, SQLITE
from modules.environments.exceptions import ValidationError
from modules.environments.models import EnvironmentCatalog, EnvironmentGeneration, EnvironmentTemplate, Snapshot
from modules.environments.sqlite_provisioner import SqliteError
from modules.operations import worker
from modules.operations.models import Operation

pytestmark = pytest.mark.django_db

KEY = "sqlite-test-capability-key-0123456789"
SCRIPT = "CREATE TABLE field (id INTEGER PRIMARY KEY, name TEXT); INSERT INTO field VALUES (1, 'north');"
CEILINGS = {"timeout_ms": 2000, "max_rows": 50, "max_bytes": 50_000, "max_db_bytes": 10 * 1024 * 1024}


@pytest.fixture
def runner(tmp_path, settings):
    root = str(tmp_path / "dbs")
    store = Store(root)
    registry = Registry(str(tmp_path / "registry.sqlite"))
    executor = SqliteExecutor(registry, root, sqlite3.sqlite_version, ceilings=CEILINGS)
    server = make_server(
        ("127.0.0.1", 0),
        KEY.encode(),
        registry,
        executor,
        engine="sqlite",
        version=sqlite3.sqlite_version,
        admin=Admin(store, executor),
    )
    threading.Thread(target=server.serve_forever, daemon=True).start()
    settings.SQLITE_RUNNER_URL = f"http://127.0.0.1:{server.server_address[1]}"
    settings.SQLITE_RUNNER_CAPABILITY_KEY = KEY
    yield store
    server.shutdown()
    server.server_close()


def template(script=SCRIPT):
    return EnvironmentTemplate.objects.create(
        engine=SQLITE,
        engine_version=ENGINE_VERSIONS[SQLITE],
        init_script=script,
        checksum=hashlib.sha256(script.encode()).hexdigest(),
    )


def author():
    return actor("content", user=uuid4(), mfa=True)


def provision(ref, number=None):
    gen = EnvironmentGeneration.objects.get(environment__uuid=ref.uuid, number=number or ref.generation)
    worker.execute(Operation.objects.get(kind="environments.provision", idempotency_key=f"provision:{gen.uuid}").uuid)
    return gen


def ready_env(script=SCRIPT):
    user, who = student()
    ref = commands.ensure(who, user.uuid, offering(), "practice", uuid4(), template(script).uuid)
    provision(ref)
    return who, queries.get(who, ref.uuid)


def read(store, gen, query="SELECT id, name FROM field ORDER BY id"):
    conn = sqlite3.connect(store.path(gen.db_name, gen.number))
    try:
        return conn.execute(query).fetchall()
    finally:
        conn.close()


def test_a_sqlite_environment_is_built_and_opened(runner):
    who, ref = ready_env()

    gen = EnvironmentGeneration.objects.get(environment__uuid=ref.uuid)
    assert ref.status == "ready" and ref.engine == SQLITE
    assert read(runner, gen) == [(1, "north")]
    assert EnvironmentCatalog.objects.get(generation=gen).tables == {"field": ["id", "name"]}


def test_reset_from_the_template_builds_the_next_generation_and_drops_the_old_one(runner):
    who, ref = ready_env()
    old = EnvironmentGeneration.objects.get(environment__uuid=ref.uuid, number=1)

    commands.reset(who, ref.uuid, 1, "template")
    new = provision(ref, 2)
    worker.execute(Operation.objects.get(kind="environments.drop", idempotency_key=f"drop:{old.uuid}").uuid)

    assert runner.ready(new.db_name, 2) and not runner.ready(old.db_name, 1)


def test_snapshot_and_reset_from_it_keep_the_data_of_the_student(runner):
    who, ref = ready_env()
    gen = EnvironmentGeneration.objects.get(environment__uuid=ref.uuid)
    conn = sqlite3.connect(runner.path(gen.db_name, 1))
    conn.execute("INSERT INTO field VALUES (2, 'south')")
    conn.commit()
    conn.close()
    token = uuid4()
    commands.freeze(who, ref.uuid, 1, token)

    commands.begin_snapshot(who, ref.uuid, token)
    worker.execute(Operation.objects.filter(kind="environments.snapshot").latest("created_at").uuid)
    snap = Snapshot.objects.get()
    commands.unfreeze(who, ref.uuid, token)
    commands.reset(who, ref.uuid, 1, queries.snapshot_ref(who, snap.uuid))
    new = provision(ref, 2)

    assert snap.status == "ready" and snap.size > 0
    assert read(runner, new) == [(1, "north"), (2, "south")]
    assert queries.get(who, ref.uuid).frozen is False


def test_a_frozen_environment_blocks_the_runner_and_unfreeze_returns_it(runner, settings):
    from modules.environments.provisioner import for_kind

    who, ref = ready_env()
    gen = EnvironmentGeneration.objects.get(environment__uuid=ref.uuid)
    token = uuid4()

    commands.freeze(who, ref.uuid, 1, token)
    assert queries.get(who, ref.uuid).frozen is True
    cluster = for_kind("practice", SQLITE, 1)
    assert cluster.take(gen.db_name, "snap_0123456789abcdef") > 0
    cluster.drop("snap_0123456789abcdef")
    commands.unfreeze(who, ref.uuid, token)

    assert queries.get(who, ref.uuid).frozen is False
    with pytest.raises(SqliteError):
        cluster.take(gen.db_name, "snap_0123456789abcdef")


def test_an_idle_sqlite_database_is_archived_and_dropped(runner):
    from datetime import timedelta

    from modules.environments.models import Environment
    from shared.actor import ActorContext, Role

    who, ref = ready_env()
    gen = EnvironmentGeneration.objects.get(environment__uuid=ref.uuid)
    Environment.objects.filter(uuid=ref.uuid).update(last_activity_at=gen.created_at - timedelta(days=15))
    service = ActorContext(user_uuid=None, correlation_id=uuid4(), roles=(Role("service"),))

    commands.archive_idle(service, ref.uuid, Environment.objects.get(uuid=ref.uuid).version)
    worker.execute(Operation.objects.get(kind="environments.drop", idempotency_key=f"drop:{gen.uuid}").uuid)

    assert not runner.ready(gen.db_name, 1)


def test_a_snapshot_over_the_quota_fails_cleanly_and_leaves_no_file(runner, settings):
    who, ref = ready_env()
    token = uuid4()
    commands.freeze(who, ref.uuid, 1, token)
    settings.LEARNING_DB_QUOTA = 1024

    commands.begin_snapshot(who, ref.uuid, token)
    worker.execute(Operation.objects.filter(kind="environments.snapshot").latest("created_at").uuid)

    assert runner.leftovers() == set()
    assert Snapshot.objects.get().status == "failed"


def test_cleanup_drops_leftovers_of_failed_sqlite_snapshots(runner):
    _, ref = ready_env()
    gen = EnvironmentGeneration.objects.get(environment__uuid=ref.uuid)
    name = "snap_0123456789abcdef"
    runner.take(gen.db_name, 1, name, 10 * 1024 * 1024)
    Snapshot.objects.create(environment=gen.environment, generation=1, db_name=name, status="failed", token=uuid4())
    assert runner.leftovers() == {name}

    maintenance.cleanup()

    assert runner.leftovers() == set()


def test_has_open_transaction_is_false_for_sqlite(runner):
    who, ref = ready_env()

    assert queries.has_open_transaction(who, ref.uuid, 1) is False


def test_a_valid_sqlite_template_passes_the_check(runner):
    ref = commands.create_template(author(), "Поле", SQLITE, SCRIPT)
    op = Operation.objects.filter(kind="environments.check_template").latest("created_at")

    worker.execute(op.uuid)

    from modules.environments.models import TemplateCheck

    assert TemplateCheck.objects.get(template__uuid=ref.uuid).status == "passed"
    assert runner.leftovers() == set()


def test_a_broken_sqlite_template_fails_the_check_with_a_text(runner):
    ref = commands.create_template(author(), "Поле", SQLITE, "CREATE TABLE a (x); INSERT INTO nope VALUES (1)")
    op = Operation.objects.filter(kind="environments.check_template").latest("created_at")

    worker.execute(op.uuid)

    from modules.environments.models import TemplateCheck

    row = TemplateCheck.objects.get(template__uuid=ref.uuid)
    assert row.status == "failed" and row.error


def test_a_sqlite_template_over_the_quota_fails_the_check(runner, settings):
    settings.LEARNING_DB_QUOTA = 64 * 1024
    fill = "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM c WHERE x < 5000) SELECT randomblob(900) FROM c"
    ref = commands.create_template(author(), "Поле", SQLITE, f"CREATE TABLE t (a); INSERT INTO t {fill};")
    op = Operation.objects.filter(kind="environments.check_template").latest("created_at")

    worker.execute(op.uuid)

    from modules.environments.models import TemplateCheck

    row = TemplateCheck.objects.get(template__uuid=ref.uuid)
    assert row.status == "failed" and row.error


def test_a_check_copy_of_a_sqlite_template_is_refused(runner):
    user, who = student()

    with pytest.raises(ValidationError):
        commands.ensure(who, user.uuid, offering(), "check", uuid4(), template().uuid)


def ready_snapshot(who, ref):
    token = uuid4()
    commands.freeze(who, ref.uuid, 1, token)
    commands.begin_snapshot(who, ref.uuid, token)
    worker.execute(Operation.objects.filter(kind="environments.snapshot").latest("created_at").uuid)
    commands.unfreeze(who, ref.uuid, token)
    return Snapshot.objects.get().uuid


def test_a_check_copy_of_a_sqlite_snapshot_is_built_apart_from_the_student_file(runner):
    who, ref = ready_env()
    orig = EnvironmentGeneration.objects.get(environment__uuid=ref.uuid)
    snap = ready_snapshot(who, ref)

    box = commands.create_check_copy(who, snap, uuid4())
    copy = provision(box)

    assert box.engine == SQLITE and box.kind == "check"
    assert copy.db_name != orig.db_name and read(runner, copy) == [(1, "north")]
    conn = sqlite3.connect(runner.path(copy.db_name, copy.number))
    conn.execute("INSERT INTO field VALUES (2, 'south')")
    conn.commit()
    conn.close()
    assert read(runner, orig) == [(1, "north")]


def test_the_check_copy_of_a_sqlite_snapshot_is_dropped_by_the_service(runner):
    from shared.actor import ActorContext, Role

    who, ref = ready_env()
    box = commands.create_check_copy(who, ready_snapshot(who, ref), uuid4())
    copy = provision(box)
    service = ActorContext(user_uuid=who.user_uuid, correlation_id=uuid4(), roles=(Role("service"),))

    commands.drop_check_copy(service, box.uuid)
    worker.execute(Operation.objects.get(kind="environments.drop", idempotency_key=f"drop:{copy.uuid}").uuid)

    assert not runner.ready(copy.db_name, copy.number)


def test_a_check_copy_keeps_the_engine_of_the_snapshot(runner):
    who, ref = ready_env()

    box = commands.create_check_copy(who, ready_snapshot(who, ref), uuid4())

    assert (box.engine, box.engine_version) == (SQLITE, ENGINE_VERSIONS[SQLITE])


def test_check_copy_context_manager_is_ready_at_once_for_sqlite_without_postgres_check_cluster(runner, monkeypatch):
    from modules.environments import check_cluster

    monkeypatch.setattr(
        check_cluster, "held", lambda: (_ for _ in ()).throw(AssertionError("check_cluster must not be touched"))
    )
    who, ref = ready_env()
    snap = ready_snapshot(who, ref)

    with commands.check_copy(who, snap) as is_ready:
        assert is_ready is True


def test_cleanup_archives_and_drops_abandoned_sqlite_check_copies_but_keeps_fresh_ones(runner):
    from datetime import timedelta

    from django.utils import timezone

    from modules.environments.models import Environment

    who, ref = ready_env()
    snap = ready_snapshot(who, ref)
    stale = commands.create_check_copy(who, snap, uuid4())
    fresh = commands.create_check_copy(who, snap, uuid4())
    stale_gen = provision(stale)
    fresh_gen = provision(fresh)
    Environment.objects.filter(uuid=stale.uuid).update(updated_at=timezone.now() - timedelta(hours=1))

    maintenance.cleanup()
    for op in Operation.objects.filter(kind="environments.drop", status="queued"):
        worker.execute(op.uuid)

    assert Environment.objects.get(uuid=stale.uuid).status == "archived"
    assert not runner.ready(stale_gen.db_name, stale_gen.number)
    assert Environment.objects.get(uuid=fresh.uuid).status == "ready"
    assert runner.ready(fresh_gen.db_name, fresh_gen.number)
