"""Лимиты под нагрузкой: 429 при перегрузке runner и обрезка результата (WORK-M1A-005, срез 1)."""

import threading
import time
from pathlib import Path

import pytest

from loadtest import driver, plan, stats
from loadtest.stats import Sample
from modules.environments import queries as environments
from modules.execution import commands
from modules.execution.exceptions import RateLimited
from modules.execution.models import ExecutionJob

pytestmark = [pytest.mark.load, pytest.mark.django_db(transaction=True), pytest.mark.usefixtures("committed")]

PLAN = {s["id"]: s for s in plan.load_plan(Path(__file__).parents[2] / "tools/loadtest/scenarios.yaml")["scenarios"]}


def attempt(env, sql):
    def task(user, i):
        try:
            ref = commands.run(env.actor, env.ref.uuid, 1, sql, None, f"load-{user}-{i}-{time.monotonic_ns()}")
        except RateLimited:
            return "RateLimited"
        return "ok" if ref.status == "succeeded" else ref.status

    return task


def poll_platform(env, stop, out):
    """Соседняя страница платформы, которой лимит runner не должен мешать."""
    while not stop.is_set():
        started = time.perf_counter()
        environments.get(env.actor, env.ref.uuid)
        out.append(Sample((time.perf_counter() - started) * 1000, "ok"))
        time.sleep(0.01)


# AC-007-13
def test_a_busy_runner_answers_429_and_the_rest_of_the_platform_stays_responsive(ready, serve):
    env = ready()
    serve(max_running=4)
    users = PLAN["limits"]["users"]
    side, stop = [], threading.Event()
    watcher = threading.Thread(target=poll_platform, args=(env, stop, side))
    watcher.start()

    try:
        samples = driver.run_users(attempt(env, "SELECT pg_sleep(0.5)"), users, 1)
    finally:
        stop.set()
        watcher.join()

    got = stats.summarize(samples)
    assert set(got["errors"]) <= {"RateLimited"}
    assert got["ok"] >= 1 and got["errors"]["RateLimited"] >= 1
    assert got["ok"] + got["errors"]["RateLimited"] == users
    assert ExecutionJob.objects.count() == users
    assert not ExecutionJob.objects.filter(status__in=("accepted", "running", "unknown")).exists()
    assert len(side) >= 5
    assert stats.summarize(side)["p95"] < PLAN["limits"]["thresholds"]["other_p95_ms"]
    plan.save("limits", {"run": got, "platform": stats.summarize(side)})


# AC-007-08
def test_a_big_result_is_truncated_the_same_way_for_everyone_under_load(ready, serve, settings):
    env = ready()
    serve()
    settings.EXECUTION = {**settings.EXECUTION, "max_rows": 100}
    rows = {}

    def task(user, i):
        try:
            ref = commands.run(
                env.actor,
                env.ref.uuid,
                1,
                "SELECT g, repeat('x', 50) FROM generate_series(1, 10000) g",
                None,
                f"big-{user}-{i}-{time.monotonic_ns()}",
            )
        except RateLimited:
            return "RateLimited"
        rows[(user, i)] = (len(ref.result.rows), ref.result.truncated, ref.result.row_count)
        return "ok"

    got = stats.summarize(driver.run_users(task, 12, 1))

    assert got["ok"] >= 1
    assert set(got["errors"]) <= {"RateLimited"}
    assert set(rows.values()) == {(100, True, 100)}
