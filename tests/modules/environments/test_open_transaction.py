"""Незавершённая транзакция при отправке (WORK-M1A-030, срез 3)."""

import threading
import time
from uuid import uuid4

import pytest
from cluster_support import clean_cluster, connect_as, db_names, db_of, make_ready  # noqa: F401
from people import actor

from modules.environments import commands, queries
from modules.environments.exceptions import NotFound, SessionOpen, VersionConflict

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("clean_cluster")]


def is_open(who, ref):
    return queries.has_open_transaction(who, ref.uuid, ref.generation)


@pytest.mark.parametrize("sql", [["BEGIN"], ["BEGIN", "SELECT 1/0"]])
def test_an_unfinished_transaction_is_seen(sql):
    _, who, ref = make_ready()
    with connect_as(db_of(ref), autocommit=True) as conn:
        for text in sql:
            _quiet(conn, text)

        assert is_open(who, ref) is True


def test_an_idle_connection_and_a_finished_transaction_are_not_open():
    _, who, ref = make_ready()
    with connect_as(db_of(ref), autocommit=True) as conn:
        assert is_open(who, ref) is False
        conn.execute("BEGIN")
        conn.execute("COMMIT")

        assert is_open(who, ref) is False


def test_only_the_owner_asks_about_the_current_generation():
    _, who, ref = make_ready()

    with pytest.raises(VersionConflict):
        queries.has_open_transaction(who, ref.uuid, 2)
    with pytest.raises(NotFound):
        queries.has_open_transaction(actor(user=uuid4()), ref.uuid, 1)


# AC-009-22
def test_the_freeze_refuses_an_open_transaction_and_leaves_it_alone():
    _, who, ref = make_ready()
    db, token = db_of(ref), uuid4()
    with connect_as(db, autocommit=True) as conn:
        conn.execute("BEGIN")
        conn.execute("INSERT INTO field VALUES (2, 'two')")
        time.sleep(1)

        with pytest.raises(SessionOpen):
            commands.freeze(who, ref.uuid, ref.generation, token)

        conn.execute("COMMIT")
        commands.unfreeze(who, ref.uuid, token)
        assert conn.execute("SELECT count(*) FROM field").fetchone() == (2,)
    with connect_as(db) as conn:
        assert db in db_names()


# AC-009-22
def test_a_query_that_ends_inside_a_transaction_fails_the_freeze(settings):
    settings.SNAPSHOTS = {**settings.SNAPSHOTS, "drain_s": 5, "freeze_s": 8}
    _, who, ref = make_ready()
    token = uuid4()
    conn = connect_as(db_of(ref))
    running = threading.Thread(target=lambda: _quiet(conn, "SELECT pg_sleep(1)"))
    running.start()
    time.sleep(0.3)

    with pytest.raises(SessionOpen):
        commands.freeze(who, ref.uuid, ref.generation, token)
    running.join()

    assert conn.execute("SELECT 1").fetchone() == (1,)
    conn.close()
    commands.unfreeze(who, ref.uuid, token)


def _quiet(conn, query):
    try:
        conn.execute(query)
    except Exception:
        pass
