from datetime import timedelta

from django.conf import settings
from django.utils import timezone

from modules.environments.contracts import CHECK
from modules.environments.exceptions import Forbidden, NotFound
from modules.environments.models import Environment


def owned(actor, environment):
    """Среда владельца; чужая, неизвестная и гостевая дают один и тот же отказ."""
    row = Environment.objects.select_related("workspace").filter(uuid=environment, workspace__owner_id=actor.user_uuid)
    env = row.first()
    # проверочную копию видят служба и преподаватель-владелец, студент не читает её и не запускает в ней SQL
    if env is None or (env.workspace.kind == CHECK and not (actor.has_role("service") or actor.has_role("teacher"))):
        raise NotFound("environment is not available")
    return env


def require_scheduler(actor):
    if actor.user_uuid is not None or not actor.has_role("service"):
        raise Forbidden("the command belongs to the scheduler")


def idle_before():
    return timezone.now() - timedelta(days=settings.ENVIRONMENT_IDLE_DAYS)
