"""WORK-M1B-004, срез 4: две вкладки, критерии S2 и S4"""

from datetime import UTC, datetime

import pytest
from cluster_support import clean_cluster, run_provision  # noqa: F401
from concurrency import together
from project_support import setup

from modules.audit.models import AuditEvent
from modules.environments.models import Environment, Snapshot
from modules.projects import commands
from modules.projects.models import StageClosure, StageSubmission

pytestmark = [pytest.mark.usefixtures("committed", "clean_cluster")]


def ready():
    offering, teacher, student = setup()
    project = commands.open_project(student, offering.uuid)
    ref = commands.open_environment(student, project.uuid, "postgresql")
    run_provision(ref, ref.generation)
    stage = commands.add_stage(teacher, offering.uuid, 1, "Этап", datetime(2027, 6, 1, tzinfo=UTC))
    return teacher, student, project, stage


def attempt(call):
    try:
        return call()
    except Exception as err:  # noqa: BLE001 - считаем типы отказов
        return err


@pytest.mark.parametrize("round_", range(2))
def test_two_tabs_submit_one_stage_once(round_):
    _, student, project, stage = ready()

    results = together(lambda: attempt(lambda: commands.submit_stage(student, project.uuid, stage.uuid, "x")), 2)

    done = {r.uuid for r in results if not isinstance(r, Exception)}
    assert len(done) == 1 and StageSubmission.objects.count() == 1 and Snapshot.objects.count() == 1
    assert all(getattr(r, "code", "") == "conflict" for r in results if isinstance(r, Exception))
    assert Environment.objects.get().frozen_by is None


@pytest.mark.parametrize("round_", range(2))
def test_two_tabs_close_one_stage_once(round_):
    teacher, _, project, stage = ready()

    results = together(lambda: commands.close_stage(teacher, project.uuid, stage.uuid).uuid, 2)

    assert results[0] == results[1] and StageClosure.objects.count() == 1
    assert AuditEvent.objects.filter(action="project.stage_closed").count() == 1
