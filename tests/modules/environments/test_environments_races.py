from uuid import uuid4

import pytest
from support import make_template, student
from test_operations_races import together

from modules.environments import commands
from modules.environments.models import Environment, EnvironmentGeneration, Workspace
from modules.operations.models import Operation

pytestmark = pytest.mark.usefixtures("committed")


# F-ENV-04
@pytest.mark.parametrize("attempt", range(3))
def test_concurrent_first_requests_make_one_environment(attempt):
    user, who = student()
    off, scope, tpl = uuid4(), uuid4(), make_template()

    refs = together(lambda: commands.ensure(who, user.uuid, off, "practice", scope, tpl.uuid), 4)

    assert len({ref.uuid for ref in refs}) == 1
    counts = (Workspace.objects.count(), Environment.objects.count(), EnvironmentGeneration.objects.count())
    assert counts == (1, 1, 1)
    assert Operation.objects.filter(kind="environments.provision").count() == 1
