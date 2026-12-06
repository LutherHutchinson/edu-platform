"""Параллельные запросы с одним ключом идемпотентности (WORK-M1A-013, срез 2)."""

import pytest
from concurrency import together
from proxy import Proxy

from modules.execution import commands
from modules.execution.models import ExecutionJob

pytestmark = pytest.mark.usefixtures("committed")


def run(env, sql, key):
    return commands.run(env.actor, env.ref.uuid, 1, sql, None, key)


def test_two_simultaneous_requests_with_one_key_make_one_run(ready, serve, settings):
    env = ready()
    srv = serve()
    proxy = Proxy(srv.server.server_port)
    settings.RUNNER_URL = f"http://127.0.0.1:{proxy.port}"
    try:
        refs = together(lambda: run(env, "SELECT pg_sleep(0.3), 1", "same"))

        assert len({r.uuid for r in refs}) == 1
        assert proxy.accepted == 1
        assert ExecutionJob.objects.count() == 1
    finally:
        proxy.close()
