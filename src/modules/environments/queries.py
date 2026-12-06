from modules.environments.access import owned
from modules.environments.contracts import READY, EnvTarget
from modules.environments.exceptions import Conflict, NotFound, VersionConflict
from modules.environments.models import EnvironmentGeneration


def get(actor, environment):
    return owned(actor, environment).to_ref()


def target(actor, environment, expected_generation):
    """Адрес поколения только для execution; поколение должно быть текущим, среда готовой."""
    env = owned(actor, environment)
    if env.status != READY:
        raise Conflict("environment is not ready")
    if env.current_generation != expected_generation:
        raise VersionConflict("generation is not current")
    return _target(EnvironmentGeneration.objects.get(environment=env, number=expected_generation), env)


def generation_target(actor, generation):
    """Адрес любого поколения своей среды, в том числе отсечённого: нужен для сверки уже начатых запусков."""
    gen = (
        EnvironmentGeneration.objects.select_related("environment")
        .filter(uuid=generation, environment__workspace__owner_id=actor.user_uuid)
        .first()
    )
    if gen is None:
        raise NotFound("environment is not available")
    return _target(gen, gen.environment)


def _target(gen, env):
    return EnvTarget(gen.db_name, gen.number, gen.uuid, env.engine, env.engine_version)
