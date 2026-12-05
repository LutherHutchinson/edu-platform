from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from django.db import connection
from support import PASSWORD, email, guest, make_user

from modules.identity import commands
from modules.identity.exceptions import RateLimited, Unauthenticated
from modules.identity.models import LoginThrottle

pytestmark = pytest.mark.usefixtures("committed")

ADDR = "10.8.8.8"
THREADS = 40


# S1
@pytest.mark.parametrize("attempt", range(3))
def test_parallel_refusals_do_not_spend_the_address_limit(settings, attempt):
    settings.LOGIN_FAILURE_LIMIT = 2
    settings.LOGIN_ADDR_LIMIT = 5
    neighbour = make_user()
    stubborn = email()
    barrier = Barrier(THREADS, timeout=30)

    def hammer(_):
        try:
            barrier.wait()
            commands.authenticate(guest(ADDR), stubborn, "ne-tot-parol-1", "")
        except (RateLimited, Unauthenticated) as err:
            return type(err).__name__
        finally:
            connection.close()

    with ThreadPoolExecutor(THREADS) as pool:
        outcomes = list(pool.map(hammer, range(THREADS)))

    assert outcomes.count("Unauthenticated") == 2
    # у email все 40 попыток, у адреса только две настоящие неудачи, у регистрации соседа одна
    assert sorted(row.count for row in LoginThrottle.objects.all()) == [1, 2, THREADS]
    commands.authenticate(guest(ADDR), neighbour.email, PASSWORD, "")
