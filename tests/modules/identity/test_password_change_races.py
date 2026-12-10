import time
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Thread
from uuid import uuid4

import pytest
from django.db import connection, transaction
from people import PASSWORD, actor, guest, make_user

from modules.identity import commands
from modules.identity.exceptions import Conflict, Unauthenticated, ValidationError
from modules.identity.models import PasswordResetToken, RoleAssignment, User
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


def test_reset_by_link_waits_for_the_user_before_touching_the_token():
    """Иначе смена из настроек и смена по ссылке берут строки в разном порядке и ловят дедлок."""
    user, issuer = make_user(), make_user()
    RoleAssignment.objects.create(user=issuer, role="teacher", granted_by=issuer)
    reset = commands.issue_password_reset(actor("teacher", user=issuer.uuid), user.uuid)

    def run():
        try:
            commands.reset_password(guest(), reset.token, "pervyj-parol-1234")
        finally:
            connection.close()

    worker = Thread(target=run)
    try:
        with transaction.atomic():
            User.objects.select_for_update().get(pk=user.pk)
            worker.start()
            time.sleep(1)
            # строка ссылки свободна, пока ждём пользователя
            PasswordResetToken.objects.select_for_update(nowait=True).get(user=user)
    finally:
        worker.join()
