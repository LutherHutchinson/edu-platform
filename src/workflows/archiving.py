"""Очистка неактивных баз практики (WORK-M1A-030)."""

from uuid import uuid4

from django.conf import settings
from django.db import transaction

from modules.assignments import commands as assignments
from modules.environments import commands as env_commands
from modules.environments import queries as environments
from modules.environments.contracts import TEMPLATE
from modules.environments.exceptions import Conflict, VersionConflict
from modules.execution import queries as executions
from shared.actor import ActorContext, Role
from workflows.practice import RESTORE_MARGIN


def archive_idle():
    actor = ActorContext(user_uuid=None, correlation_id=uuid4(), roles=(Role("service"),))
    for environment, version in environments.idle(actor):
        try:
            with transaction.atomic():
                _archive(actor, environment, version)
        except (Conflict, VersionConflict):
            # базу успели занять, дойдём до неё в другой раз
            continue


def _archive(actor, environment, version):
    source = assignments.hold_idle_database(actor, environment)
    if source == TEMPLATE:
        env_commands.archive_idle(actor, environment, version)
    elif source is not None and _saved(actor, environment, source):
        env_commands.archive_idle(actor, environment, version, source)


def _saved(actor, environment, snapshot):
    """Нынешнее состояние базы серии лежит в снимке и из него можно восстановиться."""
    state = environments.saved_state(actor, environment, snapshot)
    # копия сверх квоты не приняла бы ни одного запроса
    if state is None or state.size > settings.LEARNING_DB_QUOTA - RESTORE_MARGIN:
        return False
    return not executions.ran_since(actor, state.generation, state.since)
