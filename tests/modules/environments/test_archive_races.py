"""Очистка одновременно с обращением к базе (WORK-M1A-030, срез 1)."""

from datetime import timedelta
from uuid import uuid4

import pytest
from concurrency import together
from env_support import make_template, offering, student

from modules.environments import commands, queries
from modules.environments.exceptions import Conflict, VersionConflict
from modules.environments.models import Environment
from shared.actor import ActorContext, Role

pytestmark = pytest.mark.usefixtures("committed")


# AC-006-17
@pytest.mark.parametrize("round_", range(5))
def test_either_the_cleanup_or_the_run_wins_never_both(round_):
    user, who = student()
    ref = commands.ensure(who, user.uuid, offering(), "practice", uuid4(), make_template().uuid)
    env = Environment.objects.get()
    Environment.objects.update(status="ready", last_activity_at=env.created_at - timedelta(days=15))
    service = ActorContext(user_uuid=None, correlation_id=uuid4(), roles=(Role("service"),))
    calls = iter(
        [
            lambda: commands.archive_idle(service, ref.uuid, env.version),
            lambda: queries.target(who, ref.uuid, 1),
        ]
    )

    def one():
        call = next(calls)
        try:
            call()
        except (Conflict, VersionConflict):
            return False
        return True

    assert sorted(together(one, 2)) == [False, True]
