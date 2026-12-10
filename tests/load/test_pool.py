"""120 пользователей через пул платформы (WORK-M1A-016, срез 3).

Каждый вызов это отдельный «запрос»: соединение возвращается в пул после ответа, как в веб-процессе.
Размер пула задаёт POSTGRES_POOL_MAX; запросы сверх него ждут свободное соединение.
"""

import threading
from pathlib import Path

import pytest
from django.conf import settings
from django.db import connection, connections

from loadtest import driver, plan, stats
from modules.execution import commands

pytestmark = [pytest.mark.load, pytest.mark.usefixtures("committed")]

PLAN = plan.load_plan(Path(__file__).parents[2] / "tools/loadtest/scenarios.yaml")
USERS = 120
ROUNDS = 3


def watch(stop, seen):
    while not stop.wait(0.1):
        with connection.cursor() as cur:
            cur.execute("SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()")
            seen.append(cur.fetchone()[0])
        connections.close_all()


def test_users_beyond_the_pool_wait_instead_of_opening_connections(ready):
    limit = settings.DATABASES["default"]["OPTIONS"]["pool"]["max_size"]
    envs = [ready() for _ in range(USERS)]
    connections.close_all()

    def request(user, i):
        env = envs[user]
        try:
            ref = commands.run(env.actor, env.ref.uuid, 1, "SELECT 1", None, f"pool-{user}-{i}")
        finally:
            connections.close_all()
        return "ok" if ref.status == "succeeded" else ref.status

    stop, seen = threading.Event(), []
    watcher = threading.Thread(target=watch, args=(stop, seen))
    watcher.start()
    got = stats.summarize(driver.run_users(request, USERS, ROUNDS))
    stop.set()
    watcher.join()
    plan.save(f"pool_{limit}", {"pool_max": limit, "peak_connections": max(seen), "run": got})

    assert not got["errors"], got
    assert max(seen) <= limit
