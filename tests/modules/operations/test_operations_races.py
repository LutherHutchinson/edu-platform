from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from django.db import connection
from people import actor

from modules.operations import commands
from modules.operations.exceptions import Conflict
from modules.operations.models import Operation

pytestmark = pytest.mark.usefixtures("committed")

HASH = "a" * 64


def together(fn, n=2):
    barrier = Barrier(n, timeout=10)

    def run(_):
        try:
            barrier.wait()
            return fn()
        finally:
            connection.close()

    with ThreadPoolExecutor(n) as pool:
        return list(pool.map(run, range(n)))


# F-OPS-04
@pytest.mark.parametrize("attempt", range(3))
def test_concurrent_begin_with_one_key_makes_one_row(attempt):
    who = actor()

    ops = together(lambda: commands.begin(who, "test.kind", "same", HASH), 4)

    assert len({op.uuid for op in ops}) == 1
    assert Operation.objects.count() == 1


# F-OPS-06
@pytest.mark.parametrize("attempt", range(3))
def test_concurrent_start_gives_the_attempt_once(attempt):
    who = actor()
    op = commands.begin(who, "test.kind", "k", HASH)

    def start():
        try:
            return commands.start(who, op.uuid)
        except Conflict:
            return None

    results = together(start, 4)

    assert sorted(r for r in results if r) == [1]
    assert Operation.objects.get().attempts == 1
