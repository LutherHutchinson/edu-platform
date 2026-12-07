from uuid import uuid4

import pytest
from cluster_support import (
    Background,
    clean_cluster,  # noqa: F401
    connect_as,
    db_names,
    db_of,
    make_ready,
    make_teacher,
    run_provision,
)
from concurrency import together

from modules.environments import commands, queries
from modules.environments.models import Snapshot


def student_sql(db, *statements):
    with connect_as(db, autocommit=True) as conn:
        out = None
        for text in statements:
            cur = conn.execute(text)
            out = cur.fetchall() if cur.description else out
        return out


def freeze(who, ref):
    token = uuid4()
    commands.freeze(who, ref.uuid, ref.generation, token)
    return token


pytestmark = [pytest.mark.usefixtures("committed", "clean_cluster")]


# F-SNP-08, C19
def test_snapshots_of_different_environments_and_restores_of_one_snapshot_run_together():
    envs = []
    for i in range(3):
        _, who, ref = make_ready()
        student_sql(db_of(ref), "CREATE TABLE mark (n int)", f"INSERT INTO mark VALUES ({i})")
        envs.append((who, ref, freeze(who, ref)))
    first_who, first_ref, first_token = envs[0]
    snap = commands.snapshot(first_who, first_ref.uuid, first_token)
    checker = make_teacher()

    def restore():
        return commands.create_check_copy(checker, snap.uuid, uuid4())

    copies = together(restore, 3)
    for ref in copies:
        run_provision(ref, 1)
    shots = []

    def next_snapshot():
        who, ref, token = envs[len(shots) + 1]
        shots.append(0)
        return commands.snapshot(who, ref.uuid, token)

    results = together(next_snapshot, 2)

    assert len({db_of(c) for c in copies}) == 3
    student_sql(db_of(copies[0]), "UPDATE mark SET n = 100")
    for c in copies[1:]:
        assert student_sql(db_of(c), "SELECT n FROM mark") == [(0,)]
    assert len({r.uuid for r in results}) == 2
    assert Snapshot.objects.filter(status="ready").count() == 3
    for who, ref, token in envs:
        commands.unfreeze(who, ref.uuid, token)
        assert queries.get(who, ref.uuid).frozen is False


# P2-1 ревью
def test_late_release_does_not_undo_a_newer_freeze(monkeypatch):
    import threading
    import time

    from modules.environments import snapshots

    _, who, ref = make_ready()
    first = freeze(who, ref)
    real = snapshots.provisioner.unfreeze
    inside = threading.Event()

    def slow(name):
        inside.set()
        time.sleep(1)
        return real(name)

    monkeypatch.setattr(snapshots.provisioner, "unfreeze", slow)
    release = Background(lambda: commands.unfreeze(who, ref.uuid, first))
    inside.wait(5)

    second = Background(lambda: commands.freeze(who, ref.uuid, ref.generation, uuid4()))
    release.wait(30)
    second.wait(30)

    assert second.error is None
    assert queries.get(who, ref.uuid).frozen is True
    assert db_of(ref) + "_frz" in db_names()
    assert db_of(ref) not in db_names()
