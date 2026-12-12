import multiprocessing
from datetime import timedelta

import pytest
from cluster_support import clean_cluster, connect_as, db_names, db_of, prov  # noqa: F401
from django.utils import timezone
from submit_support import accept, accepted_events, ready_attempt
from worker_support import kill, stop_here, wait_for, worker_process

from config.celery import app
from modules.assignments import commands, submitting
from modules.assignments.models import Attempt, Submission
from modules.environments import queries as environments
from modules.environments import snapshots
from modules.environments.models import Snapshot
from modules.operations import worker
from modules.operations.models import Operation

pytestmark = pytest.mark.usefixtures("committed", "clean_cluster")

# где именно воркер погибает: вызов, до которого он доходит
PLACES = {
    "after_copy": (snapshots.provisioner, "_reassign"),
    "inside_ownership_transfer": (snapshots.provisioner, "_return_database"),
    "before_snapshot_publish": (snapshots, "_publish"),
    "before_submission": (commands, "complete_submit"),
    "before_unfreeze": (submitting, "_unfreeze"),
}


def scalar(query, *params):
    with prov.control() as conn:
        return [row[0] for row in conn.execute(query, params)]


# F-SUB, F-SNP-09, AC-009-16
@pytest.mark.parametrize("place", PLACES)
def test_killed_worker_still_gives_one_submission_and_an_open_database(place, django_db_blocker, settings, monkeypatch):
    settings.SUBMIT_WITH_DB_ENABLED = True
    env, attempt, box = ready_attempt()
    source = db_of(box)
    app.control.purge()
    reached = multiprocessing.get_context("fork").Event()

    with monkeypatch.context() as patch:
        patch.setattr(*PLACES[place], stop_here(reached))
        with worker_process(django_db_blocker) as doomed:
            op = accept(env, attempt)
            assert reached.wait(60)
            kill(doomed)
    assert Operation.objects.get(uuid=op.uuid).status == "running"

    # копию погибшего не трогают, пока не выйдут таймауты её шагов на сервере: считаем, что они вышли
    Snapshot.objects.filter(status="preparing").update(updated_at=timezone.now() - timedelta(hours=1))
    settings.OPERATIONS_STALE_AFTER = 0
    with worker_process(django_db_blocker):
        worker.sweep()
        wait_for(op.uuid, "succeeded", timeout=60)

    sub = Submission.objects.get()
    ready = Snapshot.objects.get(status="ready")
    assert Attempt.objects.get(uuid=attempt.uuid).status == "submitted"
    assert sub.manifest["snapshot"] == str(ready.uuid)
    assert accepted_events().count() == 1
    assert {n for n in db_names() if n.startswith("snap_")} == {ready.db_name}
    assert scalar("SELECT rolname FROM pg_roles WHERE rolname ~ '^snap_'") == [ready.db_name]
    owner = "SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname IN (%s, %s)"
    assert scalar(owner, source, source + "_frz") == [source]
    assert environments.get(env.student, box.uuid).frozen is False
    with connect_as(source) as conn:
        assert conn.execute("SELECT count(*) FROM field").fetchone() == (1,)
