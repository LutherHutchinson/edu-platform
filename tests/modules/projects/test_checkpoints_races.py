"""WORK-M1B-004, срез 3: две вкладки, критерии K6 и K7"""

import pytest
from cluster_support import clean_cluster, run_provision  # noqa: F401
from concurrency import together
from project_support import setup

from modules.environments import queries as environments
from modules.environments.models import Environment
from modules.projects import commands, contracts
from modules.projects.models import ProjectCheckpoint

pytestmark = [pytest.mark.usefixtures("committed", "clean_cluster")]


def ready():
    offering, _, student = setup()
    project = commands.open_project(student, offering.uuid)
    ref = commands.open_environment(student, project.uuid, "postgresql")
    run_provision(ref, ref.generation)
    return student, project


def attempt(call):
    try:
        return call()
    except Exception as err:  # noqa: BLE001 - считаем типы отказов
        return err


@pytest.mark.parametrize("round_", range(2))
def test_two_tabs_make_checkpoints_and_nothing_stays_frozen(round_):
    student, project = ready()

    results = together(lambda: attempt(lambda: commands.create_checkpoint(student, project.uuid, "точка")), 2)

    done = [r for r in results if not isinstance(r, Exception)]
    assert len(done) >= 1 and ProjectCheckpoint.objects.count() == len(done)
    assert all(getattr(r, "code", "") == "conflict" for r in results if isinstance(r, Exception))
    assert Environment.objects.get().frozen_by is None


@pytest.mark.parametrize("round_", range(2))
def test_two_tabs_restore_once(round_):
    student, project = ready()
    point = commands.create_checkpoint(student, project.uuid, "точка")

    results = together(lambda: attempt(lambda: commands.restore_checkpoint(student, project.uuid, point.uuid)), 2)

    assert sum(not isinstance(r, Exception) for r in results) == 1
    assert Environment.objects.get().current_generation == 2
    assert environments.find_project(student, project.uuid).generation == 2


@pytest.mark.parametrize("round_", range(2))
def test_two_tabs_at_the_limit_make_one_more_checkpoint_at_most(round_, monkeypatch):
    student, project = ready()
    monkeypatch.setattr(contracts, "CHECKPOINT_LIMIT", 1)

    together(lambda: attempt(lambda: commands.create_checkpoint(student, project.uuid, "точка")), 2)

    assert ProjectCheckpoint.objects.count() == 1
    assert Environment.objects.get().frozen_by is None
