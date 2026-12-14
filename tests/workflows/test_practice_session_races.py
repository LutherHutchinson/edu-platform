"""Параллельное начало сессии (WORK-M1A-030, срез 4)."""

# фикстура env импортируется из соседнего модуля и приходит в тесты параметром
# ruff: noqa: F811

import pytest
from concurrency import together
from test_student_practice_run import env  # noqa: F401

from modules.execution.models import SQLSession
from workflows import practice

pytestmark = pytest.mark.usefixtures("committed")


@pytest.mark.parametrize("round_", range(3))
def test_two_starts_at_once_open_one_session(env, serve, round_):
    serve()

    def start():
        return practice.open_session(env.student, env.offering.uuid, env.assignment.uuid).uuid

    assert len(set(together(start, 2))) == 1
    assert SQLSession.objects.count() == 1
