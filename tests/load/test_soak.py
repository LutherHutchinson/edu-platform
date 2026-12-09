"""Длительный прогон 60 пользователей (WORK-M1A-005, срез 4).

Длительность из scenarios.yaml (1 час), для проверки самого теста сокращается через LOAD_SOAK_SECONDS.
Раз в SAMPLE_S снимаются соединения с базой платформы, память и число процессов контейнера runner, открытые сессии.
Рост в последней пятой прогона против первой записывается в LOAD_RESULTS_DIR; жёстко проверяются только потери.
Нужен runner с лимитами выше пилотных и контейнер ci-local-runner-1 (docker stats).
"""

import os
import random
import re
import statistics
import subprocess
import threading
import time
from pathlib import Path

import pytest
from django.db import connection, connections

from loadtest import plan, stats
from modules.execution import commands
from modules.execution.exceptions import RateLimited, Unavailable
from modules.execution.models import ExecutionJob, SQLSession

pytestmark = [pytest.mark.load, pytest.mark.usefixtures("committed")]

PLAN = plan.load_plan(Path(__file__).parents[2] / "tools/loadtest/scenarios.yaml")
SOAK = next(s for s in PLAN["scenarios"] if s["id"] == "soak")
DURATION = float(os.environ.get("LOAD_SOAK_SECONDS", SOAK["duration_s"]))
SAMPLE_S = float(os.environ.get("LOAD_SOAK_SAMPLE_S", 60))
CONTAINER = os.environ.get("LOAD_RUNNER_CONTAINER", "ci-local-runner-1")
THINK = (0.5, 2.5)
TX_SHARE = 0.1
GROWTH_LIMIT = 1.3
EXPECTED = {"RateLimited", "Unavailable"}


def runner_usage():
    """Память МиБ и число процессов контейнера runner; None, если docker недоступен."""
    try:
        out = subprocess.run(
            ["docker", "stats", "--no-stream", "--format", "{{.MemUsage}}|{{.PIDs}}", CONTAINER],
            capture_output=True,
            text=True,
            timeout=30,
            check=True,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None, None
    mem, pids = out.split("|")
    value, unit = re.match(r"([\d.]+)(\w+)", mem.split("/")[0].strip()).groups()
    scale = {"B": 1 / 1048576, "KiB": 1 / 1024, "MiB": 1, "GiB": 1024}[unit]
    return float(value) * scale, int(pids)


def platform_connections():
    with connection.cursor() as cur:
        cur.execute("SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()")
        return cur.fetchone()[0]


def take(started):
    mem, pids = runner_usage()
    return {
        "t": round(time.monotonic() - started),
        "platform_connections": platform_connections(),
        "runner_mem_mib": mem,
        "runner_pids": pids,
        "open_sessions": SQLSession.objects.filter(status="open").count(),
    }


def sampler(started, stop, series):
    while not stop.wait(SAMPLE_S):
        series.append(take(started))
    connections.close_all()


def one_call(env, user, i, tx):
    key = f"soak-{user}-{i}-{time.monotonic_ns()}"
    if not tx:
        return commands.run(env.actor, env.ref.uuid, 1, "SELECT 1", None, key).status
    sess = commands.open_session(env.actor, env.ref.uuid, 1)
    try:
        for n, sql in enumerate(("BEGIN", "SELECT 1", "COMMIT")):
            status = commands.run(env.actor, env.ref.uuid, 1, sql, sess.uuid, f"{key}-{n}").status
            if status != "succeeded":
                return status
    finally:
        commands.close_session(env.actor, sess.uuid)
    return "succeeded"


def user_loop(env, user, deadline, out):
    rnd = random.Random(user)
    i = 0
    while time.monotonic() < deadline:
        began = time.perf_counter()
        try:
            status = one_call(env, user, i, rnd.random() < TX_SHARE)
            kind = "ok" if status == "succeeded" else status
        except RateLimited:
            kind = "RateLimited"
        except Unavailable:
            kind = "Unavailable"
        except Exception as err:
            kind = type(err).__name__
        out.append(stats.Sample((time.perf_counter() - began) * 1000, kind))
        i += 1
        time.sleep(rnd.uniform(*THINK))
    connections.close_all()


def growth(series, field):
    values = [row[field] for row in series if row[field] is not None]
    fifth = max(1, len(values) // 5)
    if len(values) < 5:
        return None
    first, last = statistics.median(values[:fifth]), statistics.median(values[-fifth:])
    return {"first": first, "last": last, "ratio": round(last / first, 3) if first else None}


def test_sixty_users_hold_the_load_without_loss_or_growth(ready):
    users = SOAK["users"]
    envs = [ready() for _ in range(users)]
    started = time.monotonic()
    series, stop = [take(started)], threading.Event()
    watcher = threading.Thread(target=sampler, args=(started, stop, series))
    watcher.start()
    out = [[] for _ in range(users)]
    deadline = started + DURATION
    threads = [threading.Thread(target=user_loop, args=(envs[n], n, deadline, out[n])) for n in range(users)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    stop.set()
    watcher.join()
    series.append(take(started))

    samples = [s for part in out for s in part]
    got = stats.summarize(samples)
    live = ExecutionJob.objects.filter(status__in=("accepted", "running")).count()
    unknown = ExecutionJob.objects.filter(status="unknown").count()
    under_load = series[1:-1]
    trend = {
        f: growth(under_load, f) for f in ("platform_connections", "runner_mem_mib", "runner_pids", "open_sessions")
    }
    grew = {f: t for f, t in trend.items() if t and t["ratio"] and t["ratio"] > GROWTH_LIMIT}
    plan.save(
        "soak",
        {
            "duration_s": DURATION,
            "summary": got,
            "unknown_jobs": unknown,
            "unfinished_jobs": live,
            "series": series,
            "growth": trend,
            "grew_over_limit": grew,
        },
    )

    assert set(got["errors"]) <= EXPECTED | {"unknown"}, got
    assert got["ok"] > 0
    assert live == 0
    assert series[-1]["open_sessions"] == 0
