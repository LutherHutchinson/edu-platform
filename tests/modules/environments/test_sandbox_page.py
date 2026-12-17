"""Запуск запроса на странице SQLite-песочницы, на настоящем SQLite runner (WORK-M1B-002, срез 6)."""

import threading
from types import SimpleNamespace
from uuid import uuid4

import pytest
from assignment_support import attempt_setup
from test_sqlite_environments import CEILINGS, KEY, provision
from web import get, post, signed_in

from edu_runner.registry import Registry
from edu_runner.server import make_server
from edu_runner.sqlite.admin import Admin
from edu_runner.sqlite.executor import SqliteExecutor
from edu_runner.sqlite.store import Store
from modules.environments.contracts import ENGINE_VERSIONS, SQLITE
from modules.environments.models import Environment

pytestmark = pytest.mark.django_db


@pytest.fixture
def pinned_runner(tmp_path, settings):
    """Runner выдаёт закреплённую версию: локальный sqlite3 может быть другим, в контейнере версия совпадает."""
    root = str(tmp_path / "dbs")
    registry = Registry(str(tmp_path / "registry.sqlite"))
    executor = SqliteExecutor(registry, root, ENGINE_VERSIONS[SQLITE], ceilings=CEILINGS)
    server = make_server(
        ("127.0.0.1", 0),
        KEY.encode(),
        registry,
        executor,
        engine="sqlite",
        version=ENGINE_VERSIONS[SQLITE],
        admin=Admin(Store(root), executor),
    )
    threading.Thread(target=server.serve_forever, daemon=True).start()
    settings.SQLITE_RUNNER_URL = f"http://127.0.0.1:{server.server_address[1]}"
    settings.SQLITE_RUNNER_CAPABILITY_KEY = KEY
    yield
    server.shutdown()
    server.server_close()


def url(stage, tail=""):
    return f"/my/courses/{stage.offering.uuid}/sandbox{tail}?engine={SQLITE}"


def test_a_query_runs_in_the_sqlite_sandbox(pinned_runner):
    stage = attempt_setup()
    client = signed_in(stage.student)
    get(client, url(stage))
    env = Environment.objects.get(workspace__engine=SQLITE)
    provision(SimpleNamespace(uuid=env.uuid, generation=1))

    data = {"sql": "SELECT 40 + 2 AS answer", "engine": SQLITE, "key": str(uuid4())}
    html = post(client, url(stage, "/run"), data).content.decode()

    assert "answer" in html and "42" in html
    assert get(client, url(stage)).content.decode().count('<textarea id="sql"') == 1
