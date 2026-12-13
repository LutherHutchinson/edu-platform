"""Настройка процессов Celery: логи, регистрация, периодические задачи."""

import os
import subprocess
import sys
from uuid import uuid4

import pytest
from celery.signals import worker_process_init
from django.conf import settings

from config import celery as config
from modules.operations import tasks, worker
from workflows import assessment

# отдельный процесс: настройка логов Celery меняет корневой логгер на весь процесс
WORKER_LOG = """
import logging, django
django.setup()
from config.celery import app
app.log.setup(loglevel=logging.WARNING)
try:
    # склейка, чтобы строка с raise в трейсбеке не содержала искомое
    raise ValueError("synthetic-" + "row-value")
except ValueError:
    logging.getLogger("workflows.assessment").exception("probe")
"""


# F-OPS-19
def test_worker_log_keeps_the_exception_text_out():
    env = os.environ | {"DJANGO_SETTINGS_MODULE": "config.settings", "PYTHONPATH": os.pathsep.join(sys.path)}

    out = subprocess.run([sys.executable, "-c", WORKER_LOG], env=env, capture_output=True, text=True, timeout=60)

    assert "probe" in out.stderr
    assert "synthetic-row-value" not in out.stderr


@pytest.mark.parametrize(
    ("task", "target", "args"),
    [
        (tasks.execute_operation, "execute", (str(uuid4()),)),
        (tasks.sweep_operations, "sweep", ()),
    ],
)
def test_task_errors_reach_celery_without_their_text(task, target, args, monkeypatch, caplog):
    def broken(*_):
        raise ValueError("synthetic-row-value")

    monkeypatch.setattr(worker, target, broken)

    with pytest.raises(RuntimeError) as err:
        task.run(*args)

    assert "synthetic-row-value" not in f"{err.value} {caplog.text}"
    assert err.value.__suppress_context__
    assert "error=ValueError" in caplog.text


def test_failed_registration_stops_the_process(monkeypatch):
    def broken():
        raise ImportError("synthetic")

    monkeypatch.setattr(assessment, "register", broken)

    with pytest.raises(SystemExit):
        config.register_workflows()


# при spawn потомок prefork не наследует реестр главного процесса
def test_workflows_are_registered_in_pool_children_too():
    assert config.register_workflows in list(worker_process_init._live_receivers(None))


# срок равный периоду выбрасывал задачи, стоило очереди задержаться на несколько секунд
def test_periodic_tasks_outlive_a_busy_queue_without_piling_up():
    for name in ("operations-sweep", "operations-relay"):
        assert settings.CELERY_BEAT_SCHEDULE[name]["options"]["expires"] == 60


# гибель потомка не должна возвращать их в очередь без предела: beat и так запустит снова
def test_periodic_tasks_are_not_returned_to_the_queue():
    assert not tasks.sweep_operations.acks_late
    assert not tasks.relay_events.acks_late


# повторный setup в потомке пула при spawn вешал его
def test_registration_does_not_set_django_up_again(monkeypatch):
    def refuse():
        raise AssertionError("django is already set up")

    monkeypatch.setattr(config.django, "setup", refuse)

    config.register_workflows()
