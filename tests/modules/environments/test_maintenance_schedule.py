from datetime import timedelta
from uuid import uuid4

import pytest
from cluster_support import clean_cluster, make_ready  # noqa: F401
from django.conf import settings
from django.utils import timezone
from worker_support import wait_until, worker_process

from config.celery import app
from modules.environments import commands, queries
from modules.environments.models import Environment

pytestmark = pytest.mark.usefixtures("committed", "clean_cluster")


@pytest.mark.parametrize("task", ["environments.recover", "environments.cleanup"])
def test_maintenance_runs_on_schedule(task):
    assert task in {entry["task"] for entry in settings.CELERY_BEAT_SCHEDULE.values()}


def test_scheduled_recover_task_unfreezes_an_abandoned_environment_in_a_worker(django_db_blocker):
    _, who, ref = make_ready()
    commands.freeze(who, ref.uuid, ref.generation, uuid4())
    Environment.objects.filter(uuid=ref.uuid).update(frozen_at=timezone.now() - timedelta(hours=1))
    app.control.purge()

    with worker_process(django_db_blocker):
        app.send_task("environments.recover")
        wait_until(lambda: not queries.get(who, ref.uuid).frozen, timeout=20)


@pytest.mark.parametrize("name", ["environments-recover", "environments-cleanup"])
def test_maintenance_runs_do_not_pile_up_while_workers_are_down(name):
    entry = settings.CELERY_BEAT_SCHEDULE[name]

    assert entry["options"]["expires"] <= entry["schedule"]
