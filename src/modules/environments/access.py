from modules.environments.exceptions import NotFound
from modules.environments.models import Environment


def owned(actor, environment):
    """Среда владельца; чужая, неизвестная и гостевая дают один и тот же отказ."""
    row = Environment.objects.select_related("workspace").filter(uuid=environment, workspace__owner_id=actor.user_uuid)
    env = row.first()
    if env is None:
        raise NotFound("environment is not available")
    return env
