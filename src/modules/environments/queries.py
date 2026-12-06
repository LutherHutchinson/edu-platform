from modules.environments.exceptions import NotFound
from modules.environments.models import Environment


def get(actor, environment):
    """Состояние среды владельцу; чужая и неизвестная среда дают один и тот же отказ."""
    env = Environment.objects.select_related("workspace").filter(uuid=environment, workspace__owner_id=actor.user_uuid)
    row = env.first()
    if row is None:
        raise NotFound("environment is not available")
    return row.to_ref()
