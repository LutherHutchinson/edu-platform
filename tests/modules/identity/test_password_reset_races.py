from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from django.db import connection
from people import PASSWORD, actor, guest, make_user

from modules.identity import commands
from modules.identity.exceptions import Conflict
from modules.identity.models import PasswordResetToken, RoleAssignment

pytestmark = pytest.mark.usefixtures("committed")


# F-RST-10
@pytest.mark.parametrize("attempt", range(3))
def test_concurrent_uses_change_password_once(attempt):
    student, issuer = make_user(), make_user()
    RoleAssignment.objects.create(user=issuer, role="teacher", granted_by=issuer)
    reset = commands.issue_password_reset(actor("teacher", user=issuer.uuid), student.uuid)
    barrier = Barrier(2, timeout=10)
    passwords = ["pervyj-parol-1234", "vtoroj-parol-5678"]

    def run(password):
        try:
            barrier.wait()
            commands.reset_password(guest(), reset.token, password)
            return "ok"
        except Conflict:
            return "conflict"
        finally:
            connection.close()

    with ThreadPoolExecutor(2) as pool:
        outcomes = sorted(pool.map(run, passwords))

    assert outcomes == ["conflict", "ok"]
    student.refresh_from_db()
    assert student.session_epoch == 2
    assert sum(student.check_password(p) for p in passwords + [PASSWORD]) == 1
    assert PasswordResetToken.objects.get().used_at is not None
