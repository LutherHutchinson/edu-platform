"""Очистка неактивных баз практики (WORK-M1A-030)."""

from uuid import uuid4

from django.db import transaction

from modules.assignments import commands as assignments
from modules.environments import commands as env_commands
from modules.environments import queries as environments
from modules.environments.exceptions import Conflict, VersionConflict
from shared.actor import ActorContext, Role


def archive_idle():
    actor = ActorContext(user_uuid=None, correlation_id=uuid4(), roles=(Role("service"),))
    for environment, version in environments.idle(actor):
        try:
            with transaction.atomic():
                if assignments.hold_idle_database(actor, environment):
                    env_commands.archive_idle(actor, environment, version)
        except (Conflict, VersionConflict):
            # базу успели занять, дойдём до неё в другой раз
            continue
