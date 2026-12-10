"""60 пользователей и стресс 65 SQL-сессий на настоящем runner (WORK-M1A-005, срез 2).

Пороги из tools/loadtest/scenarios.yaml. Тест проверяет инварианты (ничего не потеряно, лишних ошибок нет) и сохраняет
вердикт по порогам в LOAD_RESULTS_DIR; превышение порога не роняет прогон, его читает отчёт.
Нужны лимиты runner из deploy/compose.yaml, а платформенной базе max_connections около 300, пока нет пула.
"""

import threading
import time
from pathlib import Path

import pytest
from django.db import connections

from loadtest import driver, plan, stats
from modules.execution import commands
from modules.execution.exceptions import Conflict, RateLimited, Unavailable
from modules.execution.models import ExecutionJob, SQLSession

pytestmark = [pytest.mark.load, pytest.mark.usefixtures("committed")]

PLAN = plan.load_plan(Path(__file__).parents[2] / "tools/loadtest/scenarios.yaml")
SCENARIOS = {s["id"]: s for s in PLAN["scenarios"]}
REPEATS = PLAN["repeats"]
# явные отказы и неизвестный исход не потерянные результаты; их число идёт в отчёт как находка
EXPECTED = {"RateLimited", "unknown", "Unavailable"}


def key(prefix, user, i):
    return f"{prefix}-{user}-{i}-{time.monotonic_ns()}"


def run(env, sql, prefix, user, i, session=None):
    sid = session.uuid if session else None
    return commands.run(env.actor, env.ref.uuid, 1, sql, sid, key(prefix, user, i))


def call(task):
    """Исход вызова одним словом: ok, RateLimited или статус запуска."""

    def wrapped(user, i):
        try:
            ref = task(user, i)
        except RateLimited:
            return "RateLimited"
        except Unavailable:
            return "Unavailable"
        status = ref if isinstance(ref, str) else ref.status
        return "ok" if status in ("ok", "succeeded") else status

    return wrapped


def report(name, summaries, thresholds, **extra):
    verdict = plan.judge(summaries, thresholds, allowed=tuple(EXPECTED))
    errors = {}
    for got in summaries:
        for kind, n in got["errors"].items():
            errors[kind] = errors.get(kind, 0) + n
    plan.save(
        name, {"verdict": verdict, "errors_total": errors, "repeats": summaries, "thresholds": thresholds} | extra
    )
    return verdict


def assert_nothing_lost(summaries, expected):
    for got in summaries:
        assert set(got["errors"]) <= EXPECTED, got
        assert got["count"] == expected


# AC-007-01
@pytest.mark.parametrize("scenario", ["sql_users", "sql_users_peak"])
def test_users_run_select_one(ready, scenario):
    users = SCENARIOS[scenario]["users"]
    envs = [ready() for _ in range(users)]
    task = call(lambda user, i: run(envs[user], "SELECT 1", "one", user, i))

    summaries = driver.measure(task, users, 3, warmup=1, repeats=REPEATS, cleanup=connections.close_all)

    assert_nothing_lost(summaries, users * 3)
    assert all(s["ok"] > 0 for s in summaries)
    assert report(f"{scenario}_select1", summaries, SCENARIOS[scenario]["thresholds"]) != "Inconclusive"


# AC-007-06: транзакция из нескольких шагов, измеряется целиком
@pytest.mark.parametrize("scenario", ["sql_users", "sql_users_peak"])
def test_users_run_a_transaction_of_several_steps(ready, scenario):
    users = SCENARIOS[scenario]["users"]
    envs = [ready() for _ in range(users)]

    def transaction(user, i):
        env = envs[user]
        sess = commands.open_session(env.actor, env.ref.uuid, 1)
        try:
            for sql in ("BEGIN", "INSERT INTO sink VALUES (1)", "SELECT count(*) FROM sink", "COMMIT"):
                ref = run(env, sql, "tx", user, i, sess)
                if ref.status != "succeeded":
                    return ref.status
        finally:
            commands.close_session(env.actor, sess.uuid)
        return "ok"

    summaries = driver.measure(call(transaction), users, 2, warmup=1, repeats=REPEATS, cleanup=connections.close_all)

    assert_nothing_lost(summaries, users * 2)
    assert all(s["ok"] > 0 for s in summaries)
    assert report(f"{scenario}_tx", summaries, SCENARIOS[scenario]["thresholds"]) != "Inconclusive"


# AC-007-14
def test_sixty_parallel_calls_with_one_key_make_one_execution(ready):
    env = ready()
    same = "same-key"
    seen = []

    def task(user, i):
        ref = commands.run(env.actor, env.ref.uuid, 1, "SELECT pg_sleep(0.2)", None, same)
        seen.append(ref.uuid)
        return "ok"

    got = stats.summarize(driver.run_users(task, 60, 1, cleanup=connections.close_all))

    assert got["ok"] == 60
    assert ExecutionJob.objects.filter(idempotency_key=same).count() == 1
    assert len(set(seen)) == 1


def open_with_retry(env, retries):
    """Открытие сессии безопасно повторить: оборванное соединение оставляет lost-сессию, а не живую."""
    for attempt in range(3):
        try:
            return commands.open_session(env.actor, env.ref.uuid, 1)
        except Unavailable:
            retries.append(attempt)
            if attempt == 2:
                raise


# AC-007-03, 12
@pytest.mark.parametrize("scenario", ["sql_sessions", "sql_sessions_peak"])
def test_all_stress_sessions_are_open_at_the_same_time(ready, scenario):
    users = SCENARIOS[scenario]["users"]
    envs = [ready() for _ in range(users)]
    all_open = threading.Barrier(users, timeout=60)
    peak, retries = [], []

    def task(user, i):
        env = envs[user]
        try:
            sess = open_with_retry(env, retries)
        except RateLimited:
            all_open.abort()
            return "RateLimited"
        try:
            all_open.wait()
            peak.append(SQLSession.objects.filter(status="open").count())
            ref = run(env, "SELECT 1", "sess", user, i, sess)
        finally:
            commands.close_session(env.actor, sess.uuid)
        return "ok" if ref.status == "succeeded" else ref.status

    got = stats.summarize(driver.run_users(task, users, 1, cleanup=connections.close_all))

    # все сессии открыты одновременно; запрос в сессии может дать unknown, это находка отчёта, а не потеря
    assert set(got["errors"]) <= EXPECTED, got
    assert got["ok"] >= 1
    assert got["count"] == users and len(peak) == users - got["errors"].get("Unavailable", 0)
    assert max(peak) == users
    assert not SQLSession.objects.filter(status="open").exists()
    verdict = plan.judge([got], SCENARIOS[scenario]["thresholds"], allowed=tuple(EXPECTED))
    plan.save(scenario, {"verdict": verdict, "run": got, "peak_open": max(peak), "open_retries": len(retries)})


# AC-007-16
def test_two_commands_at_once_in_one_session_do_not_run_in_parallel(ready):
    # каждая сессия держит два соединения платформы, при 65 пользователях это больше max_connections базы по умолчанию
    users = 30
    envs = [ready() for _ in range(users)]
    outcomes = []

    def task(user, i):
        env = envs[user]
        sess = open_with_retry(env, [])
        first = []

        def slow():
            try:
                first.append(run(env, "SELECT pg_sleep(0.6)", "slow", user, i, sess).status)
            finally:
                connections.close_all()

        worker = threading.Thread(target=slow)
        worker.start()
        time.sleep(0.2)
        try:
            run(env, "SELECT 1", "fast", user, i, sess)
            second = "ran"
        except Conflict:
            second = "Conflict"
        worker.join()
        commands.close_session(env.actor, sess.uuid)
        outcomes.append((first[0] if first else None, second))
        return "ok"

    got = stats.summarize(driver.run_users(task, users, 1, cleanup=connections.close_all))

    assert got["ok"] == users, got
    assert set(outcomes) == {("succeeded", "Conflict")}
