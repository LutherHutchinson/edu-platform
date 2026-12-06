import pytest
from runner_env import Runner, make_database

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
