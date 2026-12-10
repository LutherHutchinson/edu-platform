"""Лимиты под нагрузкой: 429 при перегрузке runner и обрезка результата (WORK-M1A-005, срез 1).

Идут на настоящем сервисе runner (docker compose), адрес в RUNNER_URL. Runner внутри потока теста для замеров
не годится: он делит процесс и GIL с драйвером.
Проверка 429 рассчитана на малый лимит запусков: runner поднимается с RUNNER_MAX_RUNNING=8.
"""

import threading
import time
from pathlib import Path

import pytest
from django.db import connections

from loadtest import driver, plan, stats
from loadtest.stats import Sample
from modules.environments import queries as environments
from modules.execution import commands, queries
from modules.execution.exceptions import RateLimited
from modules.execution.models import ExecutionJob

pytestmark = [pytest.mark.load, pytest.mark.usefixtures("committed")]

PLAN = {s["id"]: s for s in plan.load_plan(Path(__file__).parents[2] / "tools/loadtest/scenarios.yaml")["scenarios"]}


def attempt(envs, sql):
    def task(user, i):
        env = envs[user]
        try:
            ref = commands.run(env.actor, env.ref.uuid, 1, sql, None, f"load-{user}-{i}-{time.monotonic_ns()}")
        except RateLimited:
            return "RateLimited"
        return "ok" if ref.status == "succeeded" else ref.status

    return task


def settle(envs, timeout=15):
    """Незавершённые запуски сверяются через get, как это делает клиент; возвращает, сколько их было."""
    open_jobs = list(ExecutionJob.objects.filter(status__in=("accepted", "running", "unknown")))
    owners = {env.user.uuid: env for env in envs}
    end = time.monotonic() + timeout
    for job in open_jobs:
        while time.monotonic() < end:
            if queries.get(owners[job.actor_id].actor, job.uuid).status not in ("accepted", "running", "unknown"):
                break
            time.sleep(0.1)
    return len(open_jobs)


def poll_platform(env, stop, out):
    """Соседняя страница платформы, которой лимит runner не должен мешать."""
    try:
        while not stop.is_set():
            started = time.perf_counter()
            environments.get(env.actor, env.ref.uuid)
            out.append(Sample((time.perf_counter() - started) * 1000, "ok"))
            time.sleep(0.01)
    finally:
        connections.close_all()


# AC-007-13
def test_a_busy_runner_answers_429_and_the_rest_of_the_platform_stays_responsive(ready):
    users = PLAN["limits"]["users"]
    envs = [ready() for _ in range(users)]
    side, stop = [], threading.Event()
    watcher = threading.Thread(target=poll_platform, args=(envs[0], stop, side))
    watcher.start()

    try:
        samples = driver.run_users(attempt(envs, "SELECT pg_sleep(0.5)"), users, 1, cleanup=connections.close_all)
    finally:
        stop.set()
        watcher.join()

    got = stats.summarize(samples)
    errors = got["errors"]
    # unknown это исход, который платформа сверяет с runner позже, а не потерянный результат
    assert set(errors) <= {"RateLimited", "unknown"}
    assert got["ok"] >= 1 and errors["RateLimited"] >= 1
    assert got["ok"] + sum(errors.values()) == users
    assert ExecutionJob.objects.count() == users
    settled = settle(envs)
    # сверка не придумывает исход: запуск, о котором runner не знает, остаётся unknown, а не теряется и не повторяется
    assert not ExecutionJob.objects.filter(status__in=("accepted", "running")).exists()
    assert ExecutionJob.objects.filter(status="unknown").count() == errors.get("unknown", 0)
    assert len(side) >= 5
    assert stats.summarize(side)["p95"] < PLAN["limits"]["thresholds"]["other_p95_ms"]
    plan.save(
        "limits",
        {
            "run": got,
            "settled_after": settled,
            "still_unknown": errors.get("unknown", 0),
            "platform": stats.summarize(side),
        },
    )


# AC-007-08
def test_a_big_result_is_truncated_the_same_way_for_everyone_under_load(ready, settings):
    users = 12
    envs = [ready() for _ in range(users)]
    settings.EXECUTION = {**settings.EXECUTION, "max_rows": 100}
    rows = {}

    def task(user, i):
        env = envs[user]
        sql = "SELECT g, repeat('x', 50) FROM generate_series(1, 10000) g"
        try:
            ref = commands.run(env.actor, env.ref.uuid, 1, sql, None, f"big-{user}-{i}-{time.monotonic_ns()}")
        except RateLimited:
            return "RateLimited"
        rows[(user, i)] = (len(ref.result.rows), ref.result.truncated, ref.result.row_count)
        return "ok"

    got = stats.summarize(driver.run_users(task, users, 1, cleanup=connections.close_all))

    assert got["ok"] >= 1
    assert set(got["errors"]) <= {"RateLimited"}
    assert set(rows.values()) == {(100, True, 100)}
