from modules.environments.access import owned
from modules.environments.contracts import READY, EnvTarget
from modules.environments.exceptions import Conflict, VersionConflict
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
    gen = EnvironmentGeneration.objects.get(environment=env, number=expected_generation)
    return EnvTarget(gen.db_name, gen.number, env.engine, env.engine_version)
