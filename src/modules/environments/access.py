from modules.environments.contracts import CHECK
from modules.environments.exceptions import NotFound
from modules.environments.models import Environment


def owned(actor, environment):
    """Среда владельца; чужая, неизвестная и гостевая дают один и тот же отказ."""
    row = Environment.objects.select_related("workspace").filter(uuid=environment, workspace__owner_id=actor.user_uuid)
    env = row.first()
    # проверочную копию видят служба и преподаватель-владелец, студент не читает её и не запускает в ней SQL
    if env is None or (env.workspace.kind == CHECK and not (actor.has_role("service") or actor.has_role("teacher"))):
        raise NotFound("environment is not available")
    return env
