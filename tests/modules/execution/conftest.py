import pytest
from env_support import make_template, offering, student
from runner_env import SCRIPT, Runner, make_database

from modules.environments import commands as environments
from modules.environments.contracts import READY, SANDBOX
from modules.environments.models import Environment, EnvironmentGeneration
from modules.environments.provisioner import PostgresProvisioner


@pytest.fixture
def runner(tmp_path):
    started = []

    def start(**options):
        item = Runner(tmp_path / f"registry{len(started)}.sqlite", **options)
        started.append(item)
        return item

    yield start
    for item in started:
        item.stop()


@pytest.fixture
def database():
    prov = PostgresProvisioner()
    names = []

    def make():
        names.append(make_database(prov))
        return names[-1]

    yield make
    for name in names:
        prov.drop(name)


class Ready:
    def __init__(self, user, actor, ref, db_name):
        self.user, self.actor, self.ref, self.db_name = user, actor, ref, db_name


@pytest.fixture
def ready():
    """Готовая среда владельца с настоящей базой в учебном кластере."""
    prov = PostgresProvisioner()
    names = []

    def make():
        user, who = student()
        ref = environments.ensure(who, user.uuid, offering(), SANDBOX, None, make_template().uuid)
        db = EnvironmentGeneration.objects.get(environment__uuid=ref.uuid, number=1).db_name
        prov.create(db, SCRIPT)
        names.append(db)
        Environment.objects.filter(uuid=ref.uuid).update(status=READY)
        return Ready(user, who, ref, db)

    yield make
    for name in names:
        prov.drop(name)


@pytest.fixture
def serve(runner, settings):
    """Запускает runner и направляет на него платформу."""

    def start(**options):
        srv = runner(**options)
        settings.RUNNER_URL = srv.url
        return srv

    return start
