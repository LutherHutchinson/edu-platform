import os
import secrets
import threading

import pytest
from django.conf import settings
from runner_support import KEY

from edu_runner.cluster import Cluster, Control
from edu_runner.executor import Executor
from edu_runner.registry import Registry
from edu_runner.server import make_server
from modules.environments.provisioner import PostgresProvisioner

SCRIPT = """
CREATE TABLE t (id int PRIMARY KEY, n numeric, s text);
INSERT INTO t VALUES (1, 1.10, 'north'), (2, NULL, NULL);
CREATE TABLE big AS SELECT g AS id, repeat('x', 50) AS pad FROM generate_series(1, 100) g;
CREATE TABLE sink (id int);
"""


def make_cluster(port=None, control_port=None):
    cfg = settings.LEARNING_DB
    control = Control(
        cfg["HOST"], control_port or cfg["PORT"], "runner_control", os.environ["LEARNING_RUNNER_PASSWORD"]
    )
    return Cluster(cfg["HOST"], port or cfg["PORT"], settings.LEARNING_ROLE_KEY.encode(), control)


@pytest.fixture(scope="module")
def prov():
    return PostgresProvisioner()


@pytest.fixture
def make_env(prov):
    names = []

    def make():
        name = f"env_{secrets.token_hex(8)}"
        names.append(name)
        prov.create(name, SCRIPT)
        return name

    yield make
    for name in names:
        prov.drop(name)


@pytest.fixture
def env(make_env):
    return make_env()


@pytest.fixture
def serve(tmp_path):
    started = []

    def start(port=None, control_port=None, path=None, **options):
        registry = Registry(path or tmp_path / "registry.sqlite")
        timeout = options.pop("server_timeout", 30)
        options = {"retry_every": 0.2, "grace": 0.5, "deadline": 1.0, **options}
        executor = Executor(registry, make_cluster(port, control_port), **options)
        server = make_server(("127.0.0.1", 0), KEY, registry, executor, timeout=timeout)
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        started.append((server, executor))
        return f"http://127.0.0.1:{server.server_port}"

    yield start
    for server, executor in started:
        server.shutdown()
        server.server_close()
        executor.close()
