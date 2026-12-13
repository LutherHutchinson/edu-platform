"""Настоящий runner в потоке теста, настоящий учебный кластер и среда в нём."""

import os
import secrets
import threading

from django.conf import settings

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


def cluster(port=None, check=False):
    cfg = settings.CHECK_DB if check else settings.LEARNING_DB
    password = os.environ["CHECK_RUNNER_PASSWORD" if check else "LEARNING_RUNNER_PASSWORD"]
    control = Control(cfg["HOST"], cfg["PORT"], "runner_control", password)
    return Cluster(cfg["HOST"], port or cfg["PORT"], settings.LEARNING_ROLE_KEY.encode(), control)


class Runner:
    def __init__(self, path, port=None, check=False, **options):
        self.registry = Registry(path)
        options = {"retry_every": 0.2, "grace": 0.5, "deadline": 1.0, **options}
        self.executor = Executor(self.registry, cluster(port, check), **options)
        key = (settings.CHECK_RUNNER_CAPABILITY_KEY if check else settings.RUNNER_CAPABILITY_KEY).encode()
        self.server = make_server(("127.0.0.1", 0), key, self.registry, self.executor)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.executor.close()


def make_database(prov=None):
    prov = prov or PostgresProvisioner()
    name = f"env_{secrets.token_hex(8)}"
    prov.create(name, SCRIPT)
    return name
