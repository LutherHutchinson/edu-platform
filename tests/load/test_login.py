"""Одновременный вход 120 пользователей с одного адреса (WORK-M1A-016, срез 4).

Группа в аудитории вуза выходит в сеть с одного адреса, поэтому адрес у всех общий.
Платформенной базе нужен пул больше числа потоков или POSTGRES_POOL_MAX=0.
"""

from pathlib import Path
from uuid import uuid4

import pytest
from django.db import connections
from people import PASSWORD, make_user

from loadtest import driver, plan, stats
from modules.identity import commands
from shared.actor import ActorContext
from shared.errors import AppError

pytestmark = [pytest.mark.load, pytest.mark.usefixtures("committed")]

PLAN = plan.load_plan(Path(__file__).parents[2] / "tools/loadtest/scenarios.yaml")
LOGIN = next(s for s in PLAN["scenarios"] if s["id"] == "login_peak")


def test_a_whole_audience_signs_in_from_one_address():
    users = LOGIN["users"]
    emails = [make_user().email for _ in range(users)]
    addr = "203.0.113.7"

    def task(user, i):
        actor = ActorContext(user_uuid=None, correlation_id=uuid4(), client_addr=addr)
        try:
            commands.authenticate(actor, emails[user], PASSWORD, "")
        except AppError as err:
            return type(err).__name__
        return "ok"

    got = stats.summarize(driver.run_users(task, users, 1, cleanup=connections.close_all))
    verdict = plan.judge([got], LOGIN["thresholds"])
    plan.save("login_peak", {"verdict": verdict, "run": got})

    assert not got["errors"], got
