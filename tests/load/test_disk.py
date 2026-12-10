"""Объём учебного кластера на 600 баз (WORK-M1A-016, срез 4).

База создаётся из тестового шаблона с крошечным набором данных, поэтому цифра это нижняя оценка.
Объём читается через docker exec, контейнер задаёт LOAD_LEARNING_CONTAINER.
"""

import os
import subprocess

import pytest

from loadtest import plan

pytestmark = [pytest.mark.load, pytest.mark.usefixtures("committed")]

DATABASES = 600
CONTAINER = os.environ.get("LOAD_LEARNING_CONTAINER", "ci-local-learning-db-1")


def used_mib():
    out = subprocess.run(
        ["docker", "exec", CONTAINER, "du", "-sk", "/var/lib/postgresql"],
        capture_output=True,
        text=True,
        timeout=120,
        check=True,
    ).stdout
    return int(out.split()[0]) / 1024


def test_six_hundred_databases_fit_on_disk(ready):
    before = used_mib()
    for _ in range(DATABASES):
        ready()
    after = used_mib()

    plan.save("disk", {"databases": DATABASES, "before_mib": before, "after_mib": after})
    assert after > before
