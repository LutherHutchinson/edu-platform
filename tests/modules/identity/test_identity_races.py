import threading
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from django.db import connection, transaction
from support import PASSWORD, admin_actor, code, email, guest, make_admin, make_user, service

from modules.identity import commands
from modules.identity.exceptions import Conflict, RateLimited, Unauthenticated
from modules.identity.models import RoleAssignment, User

pytestmark = pytest.mark.usefixtures("committed")


def race(call):
    """Два одновременных вызова на отдельных соединениях; возвращает результаты или имена ошибок."""
    barrier = Barrier(2, timeout=10)

    def run(i):
        try:
            barrier.wait()
            return call(i)
        except (Conflict, RateLimited, Unauthenticated) as err:
            return type(err).__name__
        finally:
            connection.close()

    with ThreadPoolExecutor(2) as pool:
        return list(pool.map(run, range(2)))


def results(outcomes):
    return sorted(o if isinstance(o, str) else "ok" for o in outcomes)


def test_threads_use_separate_connections():
    held = threading.Barrier(2, timeout=10)

    def backend(_):
        with transaction.atomic(), connection.cursor() as cur:
            cur.execute("SELECT pg_backend_pid()")
            pid = str(cur.fetchone()[0])
            # без этого пул может отдать второму потоку уже возвращённое соединение
            held.wait()
            return pid

    assert len(set(race(backend))) == 2


# F-IAM-02
@pytest.mark.parametrize("attempt", range(3))
def test_one_code_logs_in_once(attempt):
    user, secret = make_admin()
    value = code(secret)

    outcomes = race(lambda i: commands.authenticate(guest(), user.email, PASSWORD, value))

    assert results(outcomes) == ["Unauthenticated", "ok"]


# F-IAM-03
@pytest.mark.parametrize("attempt", range(3))
def test_concurrent_assignments_create_one_role(attempt):
    actor = admin_actor()
    target = make_user()

    outcomes = race(lambda i: commands.assign_role(actor, target.uuid, "teacher", None))

    assert results(outcomes) == ["Conflict", "ok"]
    assert RoleAssignment.objects.filter(user=target, revoked_at=None).count() == 1


# F-IAM-04
@pytest.mark.parametrize("attempt", range(3))
def test_concurrent_registrations_create_one_user(attempt):
    address = email()

    outcomes = race(lambda i: commands.register(guest(f"10.1.0.{i}"), address, PASSWORD, "Имя"))

    assert outcomes == [None, None]
    assert User.objects.filter(email=address).count() == 1


# F-IAM-09
@pytest.mark.parametrize("attempt", range(3))
def test_last_login_attempt_is_not_shared(settings, attempt):
    settings.LOGIN_FAILURE_LIMIT = 2
    user = make_user()
    with pytest.raises(Unauthenticated):
        commands.authenticate(guest(), user.email, "ne-tot-parol-1", "")

    outcomes = race(lambda i: commands.authenticate(guest(), user.email, "ne-tot-parol-1", ""))

    assert results(outcomes) == ["RateLimited", "Unauthenticated"]


def test_last_registration_attempt_is_not_shared(settings):
    settings.REGISTER_LIMIT = 1

    outcomes = race(lambda i: commands.register(guest("10.2.0.1"), email(), PASSWORD, "Имя"))

    assert results(outcomes) == ["RateLimited", "ok"]


def test_concurrent_bootstrap_gives_one_admin():
    users = [make_user(), make_user()]

    outcomes = race(lambda i: commands.bootstrap_admin(service(), users[i].email))

    assert results(outcomes) == ["Conflict", "ok"]
    assert RoleAssignment.objects.filter(role="admin").count() == 1
