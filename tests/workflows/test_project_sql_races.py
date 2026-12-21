"""WORK-M1B-004, срез 6: параллельное начало сессии, критерий Q10"""

import pytest
from cluster_support import clean_cluster, run_provision  # noqa: F401
from concurrency import together
from project_support import setup

from modules.environments import queries as environments
from modules.execution.models import SQLSession
from modules.projects import commands
from workflows import project_sql

pytestmark = pytest.mark.usefixtures("committed", "clean_cluster")


@pytest.mark.parametrize("round_", range(3))
def test_two_starts_at_once_open_one_session(serve, round_):
    serve()
    offering, _, student = setup()
    project = commands.open_project(student, offering.uuid)
    commands.open_environment(student, project.uuid, "postgresql")
    env = environments.find_project(student, project.uuid)
    run_provision(env, env.generation)

    def start():
        return project_sql.open_session(student, offering.uuid).uuid

    assert len(set(together(start, 2))) == 1
    assert SQLSession.objects.count() == 1
