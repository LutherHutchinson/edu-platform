from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import pytest
from django.db import connection
from people import PASSWORD, make_user

from modules.identity import commands
from modules.identity.exceptions import Conflict, Unauthenticated, ValidationError
from shared.actor import ActorContext

pytestmark = pytest.mark.usefixtures("committed")


@pytest.mark.parametrize("attempt", range(3))
def test_two_sessions_change_the_password_once(attempt):
    user = make_user()
    barrier = Barrier(2, timeout=10)
    passwords = ["pervyj-parol-1234", "vtoroj-parol-5678"]

    def run(password):
        who = ActorContext(user_uuid=user.uuid, correlation_id=uuid4(), session_epoch=user.session_epoch)
        try:
            barrier.wait()
            commands.change_password(who, PASSWORD, password, "")
            return "ok"
        # опоздавший видит либо уже новый пароль, либо уже новую эпоху
        except (Conflict, Unauthenticated, ValidationError) as err:
            return type(err).__name__
        finally:
            connection.close()

    with ThreadPoolExecutor(2) as pool:
        outcomes = list(pool.map(run, passwords))

    assert outcomes.count("ok") == 1
    user.refresh_from_db()
    assert user.session_epoch == 2
    assert sum(user.check_password(p) for p in passwords + [PASSWORD]) == 1
