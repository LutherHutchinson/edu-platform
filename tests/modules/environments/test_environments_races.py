from uuid import uuid4

import pytest
from concurrency import together
from env_support import make_template, student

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


# F-ENV-07
@pytest.mark.parametrize("attempt", range(3))
def test_concurrent_resets_make_one_new_generation(attempt):
    from modules.environments.exceptions import VersionConflict

    user, who = student()
    ref = commands.ensure(who, user.uuid, uuid4(), "practice", uuid4(), make_template().uuid)
    Environment.objects.update(status="ready")

    def reset():
        try:
            return commands.reset(who, ref.uuid, 1, "template")
        except VersionConflict:
            return None

    results = together(reset, 4)

    assert len([r for r in results if r]) == 1
    assert EnvironmentGeneration.objects.filter(environment__uuid=ref.uuid).count() == 2
    assert Operation.objects.filter(kind="environments.provision").count() == 2
