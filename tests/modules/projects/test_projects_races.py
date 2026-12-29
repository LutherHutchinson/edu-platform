import pytest
from concurrency import together
from project_support import setup

from modules.environments.models import Workspace
from modules.projects import commands
from modules.projects.models import Project

pytestmark = pytest.mark.usefixtures("committed")


@pytest.mark.parametrize("round_", range(3))
def test_two_tabs_open_one_project(round_):
    offering, _, student = setup()

    refs = together(lambda: commands.open_project(student, offering.uuid).uuid, 2)

    assert refs[0] == refs[1] and Project.objects.count() == 1


@pytest.mark.parametrize("round_", range(3))
def test_two_tabs_open_one_project_environment(round_):
    offering, _, student = setup()
    project = commands.open_project(student, offering.uuid)

    refs = together(lambda: commands.open_environment(student, project.uuid, "postgresql").uuid, 2)

    assert refs[0] == refs[1] and Workspace.objects.filter(kind="project").count() == 1
