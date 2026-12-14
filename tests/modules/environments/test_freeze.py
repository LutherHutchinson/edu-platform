import threading
import time
from datetime import timedelta
from uuid import uuid4

import psycopg
import pytest
from cluster_support import clean_cluster, connect_as, db_names, db_of, make_ready  # noqa: F401
from django.db import connection
from django.utils import timezone
from people import actor, guest

from modules.audit.models import AuditEvent
from modules.environments import commands, maintenance, queries
from modules.environments.exceptions import Conflict, NotFound, Unavailable, ValidationError, VersionConflict
from modules.environments.models import Environment, EnvironmentGeneration

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("clean_cluster")]


def frozen(db):
    return db + "_frz"


def freeze(who, ref, token=None, generation=None):
    token = token or uuid4()
    return token, commands.freeze(who, ref.uuid, generation or ref.generation, token)


def can_login(name, password=None):
    try:
        connect_as(name, password).close()
    except psycopg.OperationalError:
        return False
    return True


# F-SNP-04
def test_freeze_closes_the_database_and_unfreeze_opens_it_with_data_intact():
    _, who, ref = make_ready()
    db = db_of(ref)

    token, fz = freeze(who, ref)

    assert (fz.token, fz.generation) == (token, 1)
    assert db not in db_names() and frozen(db) in db_names()
    assert can_login(db) is False
    assert queries.get(who, ref.uuid).frozen is True

    commands.unfreeze(who, ref.uuid, token)

    assert db in db_names() and frozen(db) not in db_names()
    with connect_as(db) as conn:
        assert conn.execute("SELECT name FROM field WHERE id = 1").fetchone() == ("one",)
    assert queries.get(who, ref.uuid).frozen is False


# F-SNP-04, C04
def test_writes_during_the_freeze_are_either_in_the_frozen_database_or_refused():
    _, who, ref = make_ready()
    db = db_of(ref)
    acked, stop = [], threading.Event()

    def writer():
        i = 100
        while not stop.is_set():
            try:
                with connect_as(db, autocommit=True) as conn:
                    while not stop.is_set():
                        conn.execute("INSERT INTO field VALUES (%s, 'w')", [i])
                        acked.append(i)
                        i += 1
            except psycopg.Error:
                time.sleep(0.01)
        # connect_as ходит в ORM, без close поток оставит сессию в test-БД
        connection.close()

    thread = threading.Thread(target=writer)
    thread.start()
    time.sleep(0.3)
    try:
        token, _ = freeze(who, ref)
        done = list(acked)
        time.sleep(0.5)
    finally:
        stop.set()
        thread.join()

    with _admin(frozen(db)) as conn:
        rows = {r[0] for r in conn.execute("SELECT id FROM field WHERE id >= 100")}
    assert set(done) <= rows
    assert len(rows - set(done)) <= 1
    commands.unfreeze(who, ref.uuid, token)


def _admin(name):
    from cluster_support import prov

    return prov.control(name)


# F-SNP-04, C05
def test_login_racing_with_the_freeze_leaves_no_sessions_once_it_is_confirmed():
    _, who, ref = make_ready()
    db = db_of(ref)
    stop, successes = threading.Event(), []

    def knock():
        while not stop.is_set():
            try:
                connect_as(db).close()
                successes.append(time.monotonic())
            except psycopg.Error:
                pass
        # connect_as ходит в ORM, без close поток оставит сессию в test-БД
        connection.close()

    thread = threading.Thread(target=knock)
    thread.start()
    time.sleep(0.2)
    try:
        freeze(who, ref)
        confirmed = time.monotonic()
        time.sleep(0.5)
    finally:
        stop.set()
        thread.join()

    assert all(t <= confirmed for t in successes)
    with _admin("postgres") as conn:
        left = conn.execute("SELECT count(*) FROM pg_stat_activity WHERE usename = %s", [db]).fetchone()[0]
    assert left == 0


# F-SNP-05, N06
def test_student_cannot_get_around_the_freeze_by_changing_own_role():
    _, who, ref = make_ready()
    db = db_of(ref)
    with connect_as(db, autocommit=True) as conn:
        conn.execute(
            psycopg.sql.SQL("ALTER ROLE {} SET default_transaction_read_only = off").format(psycopg.sql.Identifier(db))
        )
        conn.execute(psycopg.sql.SQL("ALTER ROLE {} PASSWORD 'student-chose-this'").format(psycopg.sql.Identifier(db)))

    freeze(who, ref)

    assert can_login(db, "student-chose-this") is False


# F-SNP-06, B09
def test_unreachable_cluster_does_not_confirm_the_freeze_and_unfreeze_restores_everything(settings):
    _, who, ref = make_ready()
    db = db_of(ref)
    token = uuid4()
    good = settings.LEARNING_DB
    settings.LEARNING_DB = {**good, "PORT": "1"}

    with pytest.raises(Unavailable):
        commands.freeze(who, ref.uuid, ref.generation, token)

    settings.LEARNING_DB = good
    assert db in db_names()
    commands.unfreeze(who, ref.uuid, token)
    assert can_login(db) and queries.get(who, ref.uuid).frozen is False


# F-SNP-06, B09
def test_query_that_outlives_the_drain_fails_the_freeze_and_leaves_the_database_working(settings):
    _, who, ref = make_ready()
    db = db_of(ref)
    settings.SNAPSHOTS = {**settings.SNAPSHOTS, "drain_s": 5, "freeze_s": 1}
    conn = connect_as(db, autocommit=True)
    runner = threading.Thread(target=lambda: _quiet(conn, "SELECT pg_sleep(4)"))
    runner.start()
    time.sleep(0.3)
    token = uuid4()

    with pytest.raises(Unavailable):
        commands.freeze(who, ref.uuid, ref.generation, token)
    runner.join()

    commands.unfreeze(who, ref.uuid, token)
    assert db in db_names() and frozen(db) not in db_names()
    assert can_login(db)


def _quiet(conn, query):
    try:
        conn.execute(query)
    except psycopg.Error:
        pass


# F-SNP-07, C10
def test_stale_generation_and_unready_environment_are_refused():
    _, who, ref = make_ready()

    with pytest.raises(VersionConflict):
        commands.freeze(who, ref.uuid, 2, uuid4())
    Environment.objects.update(status="provisioning")
    with pytest.raises(Conflict):
        commands.freeze(who, ref.uuid, 1, uuid4())

    assert queries.get(who, ref.uuid).frozen is False


# F-SNP-07, C10
def test_reset_during_the_freeze_is_a_conflict_and_works_after_unfreeze():
    _, who, ref = make_ready()
    token, _ = freeze(who, ref)

    with pytest.raises(Conflict):
        commands.reset(who, ref.uuid, 1, "template")
    assert queries.get(who, ref.uuid).generation == 1
    assert EnvironmentGeneration.objects.count() == 1

    commands.unfreeze(who, ref.uuid, token)
    assert commands.reset(who, ref.uuid, 1, "template").generation == 2


def test_frozen_environment_gives_execution_no_target():
    _, who, ref = make_ready()
    token, _ = freeze(who, ref)

    with pytest.raises(Conflict):
        queries.target(who, ref.uuid, 1)

    commands.unfreeze(who, ref.uuid, token)
    assert queries.target(who, ref.uuid, 1).generation == 1


# F-SNP-07, C11
def test_foreign_and_late_tokens_change_nothing():
    _, who, ref = make_ready()
    db = db_of(ref)
    mine, _ = freeze(who, ref)

    with pytest.raises(Conflict):
        commands.freeze(who, ref.uuid, 1, uuid4())
    commands.unfreeze(who, ref.uuid, uuid4())
    assert frozen(db) in db_names() and queries.get(who, ref.uuid).frozen is True

    assert commands.freeze(who, ref.uuid, 1, mine).token == mine
    commands.unfreeze(who, ref.uuid, mine)
    commands.unfreeze(who, ref.uuid, mine)
    assert db in db_names() and queries.get(who, ref.uuid).frozen is False

    other, _ = freeze(who, ref)
    commands.unfreeze(who, ref.uuid, mine)
    assert frozen(db) in db_names() and queries.get(who, ref.uuid).frozen is True
    commands.unfreeze(who, ref.uuid, other)
    assert can_login(db)


def test_freeze_is_audited_once_and_without_names():
    _, who, ref = make_ready()
    token, _ = freeze(who, ref)
    commands.freeze(who, ref.uuid, 1, token)

    events = AuditEvent.objects.filter(action="environment.frozen")

    assert events.count() == 1
    assert db_of(ref) not in repr(list(events.values()))
    commands.unfreeze(who, ref.uuid, token)


def test_only_the_owner_freezes_and_input_is_validated():
    _, who, ref = make_ready()
    stranger = actor(user=uuid4())

    for caller in (stranger, guest()):
        with pytest.raises(NotFound):
            commands.freeze(caller, ref.uuid, 1, uuid4())
        with pytest.raises(NotFound):
            commands.unfreeze(caller, ref.uuid, uuid4())
    for token, generation in (("x", 1), (None, 1), (uuid4(), True), (uuid4(), "1"), (uuid4(), 0)):
        with pytest.raises(ValidationError):
            commands.freeze(who, ref.uuid, generation, token)
    with pytest.raises(ValidationError):
        commands.unfreeze(who, ref.uuid, "x")


def test_application_role_can_freeze_and_unfreeze():
    _, who, ref = make_ready()
    with connection.cursor() as cur:
        cur.execute("SET LOCAL ROLE edu_app")

    token, _ = freeze(who, ref)
    assert queries.get(who, ref.uuid).frozen is True
    commands.unfreeze(who, ref.uuid, token)

    assert queries.get(who, ref.uuid).frozen is False


def test_unfreeze_gives_back_temporary_privilege_too():
    _, who, ref = make_ready()
    db = db_of(ref)
    token, _ = freeze(who, ref)
    prov = commands.provisioner
    with prov.control() as conn:
        conn.execute(f'REVOKE TEMPORARY ON DATABASE "{frozen(db)}" FROM "{db}"')

    commands.unfreeze(who, ref.uuid, token)

    with prov.control() as conn:
        row = conn.execute(
            "SELECT has_database_privilege(%s, %s, 'CONNECT'), has_database_privilege(%s, %s, 'TEMPORARY')",
            [db, db, db, db],
        ).fetchone()
    assert row == (True, True)


def test_source_access_check_does_not_fail_when_the_environment_role_is_missing():
    prov = commands.provisioner
    name = f"env_{uuid4().hex[:16]}"
    with prov.control() as conn:
        conn.execute(f'CREATE DATABASE "{name}"')
    try:
        assert prov.has_source_access(name) is False
    finally:
        with prov.control() as conn:
            conn.execute(f'DROP DATABASE IF EXISTS "{name}"')


# повтор отправки после долгого простоя: recover не должен разморозить базу перед снимком
def test_repeated_freeze_with_the_same_token_restarts_the_hold_time():
    _, who, ref = make_ready()
    token = uuid4()
    commands.freeze(who, ref.uuid, ref.generation, token)
    Environment.objects.filter(uuid=ref.uuid).update(frozen_at=timezone.now() - timedelta(hours=1))

    commands.freeze(who, ref.uuid, ref.generation, token)
    maintenance.recover()

    assert queries.get(who, ref.uuid).frozen is True


# срок вышел на момент отбора, но повтор заморозил заново раньше, чем recover взял блокировку
def test_recover_keeps_a_freeze_renewed_after_selection(monkeypatch):
    _, who, ref = make_ready()
    token, _ = freeze(who, ref)
    Environment.objects.filter(uuid=ref.uuid).update(frozen_at=timezone.now() - timedelta(hours=1))
    release = maintenance.snapshots.release

    def refreeze_then_release(*args, **kwargs):
        freeze(who, ref, token)
        return release(*args, **kwargs)

    monkeypatch.setattr(maintenance.snapshots, "release", refreeze_then_release)
    maintenance.recover()

    assert queries.get(who, ref.uuid).frozen is True
