from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from django.db import connection
from django.utils import timezone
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


@pytest.mark.parametrize("attempt", range(3))
def test_concurrent_issues_leave_one_live_token(attempt):
    student, issuer = make_user(), make_user()
    RoleAssignment.objects.create(user=issuer, role="teacher", granted_by=issuer)
    who = actor("teacher", user=issuer.uuid)
    barrier = Barrier(2, timeout=10)

    def run(_):
        try:
            barrier.wait()
            return commands.issue_password_reset(who, student.uuid).token
        finally:
            connection.close()

    with ThreadPoolExecutor(2) as pool:
        tokens = list(pool.map(run, range(2)))

    live = PasswordResetToken.objects.filter(used_at=None, expires_at__gt=timezone.now())
    assert live.count() == 1
    assert len(set(tokens)) == 2
