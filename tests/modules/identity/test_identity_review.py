"""Сценарии по итогам независимого ревью WORK-M0-009."""

import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

import psycopg
import psycopg.sql
import pytest
from django.db import IntegrityError, connection, transaction
from support import (
    PASSWORD,
    actor_of,
    admin_actor,
    code,
    email,
    enroll,
    guest,
    login,
    make_admin,
    make_user,
    service,
)
from test_identity_races import race, results

from modules.audit import queries as audit
from modules.audit.contracts import USER, ObjectRef
from modules.identity import commands
from modules.identity.contracts import Scope, TotpEnrollment
from modules.identity.exceptions import Forbidden, RateLimited, Unauthenticated, ValidationError
from modules.identity.models import RoleAssignment, TotpDevice, User

ROOT = Path(__file__).resolve().parents[3]


@contextmanager
def database_errors():
    """Ошибки запросов: каждую из них сервер пишет в свой лог."""
    errors = []

    def watch(execute, *args):
        try:
            return execute(*args)
        except Exception as err:
            errors.append(type(err).__name__)
            raise

    with connection.execute_wrapper(watch):
        yield errors


def other_connection(autocommit=True):
    cfg = connection.settings_dict
    return psycopg.connect(
        host=cfg["HOST"],
        port=cfg["PORT"],
        dbname=cfg["NAME"],
        user=cfg["USER"],
        password=cfg["PASSWORD"],
        autocommit=autocommit,
    )


def against_uncommitted(sql, params, call):
    """Выполняет call, пока чужая транзакция держит конфликтующую строку, затем фиксирует её."""

    def run():
        try:
            with database_errors() as errors:
                try:
                    return call(), errors
                except Exception as err:
                    return type(err).__name__, errors
        finally:
            connection.close()

    with other_connection(autocommit=False) as holder, other_connection() as watcher, ThreadPoolExecutor(1) as pool:
        holder.execute(sql, params)
        future = pool.submit(run)
        waiting = (
            "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND wait_event_type = 'Lock'"
        )
        deadline = time.monotonic() + 10
        while not watcher.execute(waiting).fetchone()[0]:
            assert not future.done() and time.monotonic() < deadline, "call did not wait for the lock"
            time.sleep(0.02)
        holder.commit()
        return future.result(timeout=10)


def server_log():
    cmd = ["docker", "compose", "-f", str(ROOT / "deploy/compose.yaml"), "logs", "--since", "2m", "db"]
    return subprocess.run(cmd, capture_output=True, text=True, check=True).stdout


# B1
@pytest.mark.django_db
def test_taken_email_causes_no_database_error():
    user = make_user()

    with database_errors() as errors:
        commands.register(guest(), user.email, PASSWORD, "Другой")

    assert errors == []


def test_concurrently_taken_email_causes_no_database_error(committed):
    address = email()
    sql = (
        "INSERT INTO identity_user (uuid, created_at, updated_at, version, email, password_hash, full_name,"
        " status, is_staff_account, session_epoch)"
        " VALUES (gen_random_uuid(), now(), now(), 1, %s, 'x', 'x', 'active', false, 1)"
    )

    outcome, errors = against_uncommitted(sql, [address], lambda: commands.register(guest(), address, PASSWORD, "Имя"))

    assert (outcome, errors) == (None, [])
    assert User.objects.filter(email=address).count() == 1


def test_concurrent_enrollment_causes_no_database_error(committed):
    user = make_user()
    commands.bootstrap_admin(service(), user.email)
    sql = (
        "INSERT INTO identity_totpdevice (uuid, created_at, updated_at, version, secret_encrypted, user_id)"
        " VALUES (gen_random_uuid(), now(), now(), 1, 'x', %s)"
    )

    outcome, errors = against_uncommitted(sql, [user.pk], lambda: commands.enroll_totp(guest(), user.email, PASSWORD))

    assert errors == []
    assert isinstance(outcome, TotpEnrollment)
    commands.confirm_totp(guest(), user.email, PASSWORD, code(outcome.secret))


def test_server_log_does_not_quote_failed_statements(committed):
    constraint, marker = f"probe_{uuid4().hex}", f"value_{uuid4().hex}"
    with other_connection() as conn:
        conn.execute(f"CREATE TEMP TABLE probe (x text CONSTRAINT {constraint} UNIQUE)")
        conn.execute("INSERT INTO probe VALUES (%s)", [marker])
        with pytest.raises(psycopg.errors.UniqueViolation):
            conn.execute(psycopg.sql.SQL("INSERT INTO probe VALUES ({})").format(marker))

    deadline = time.monotonic() + 10
    while constraint not in (log := server_log()):
        assert time.monotonic() < deadline, "error did not reach the server log"
        time.sleep(0.1)
    assert marker not in log


# N2
@pytest.mark.django_db
def test_admin_role_cannot_be_scoped():
    admin, target = admin_actor(), make_user()

    with pytest.raises(ValidationError):
        commands.assign_role(admin, target.uuid, "admin", Scope("offering", uuid4()))

    assert not RoleAssignment.objects.filter(user=target).exists()


@pytest.mark.django_db
def test_scoped_admin_row_gives_no_rights():
    user = make_user()
    RoleAssignment.objects.create(user=user, role="admin", scope_type="offering", scope_uuid=uuid4())
    User.objects.filter(pk=user.pk).update(is_staff_account=True)
    actor = actor_of(login(user, enroll(user)))

    with pytest.raises(Forbidden):
        commands.assign_role(actor, user.uuid, "teacher", None)
    with pytest.raises(Forbidden):
        audit.events_for(actor, ObjectRef(USER, uuid4()))
    commands.bootstrap_admin(service(), make_user().email)


# пробелы в покрытии
@pytest.mark.django_db
def test_unconfirmed_device_does_not_log_in():
    user = make_user()
    commands.bootstrap_admin(service(), user.email)
    secret = commands.enroll_totp(guest(), user.email, PASSWORD).secret

    with pytest.raises(Unauthenticated):
        login(user, secret)


@pytest.mark.django_db
@pytest.mark.parametrize("shift", [-2, 3])
def test_code_outside_window_is_rejected(shift):
    user, secret = make_admin()

    with pytest.raises(Unauthenticated):
        commands.authenticate(guest(), user.email, PASSWORD, code(secret, shift))


@pytest.mark.django_db
def test_wrong_confirmation_codes_use_the_limit(settings):
    user = make_user()
    commands.bootstrap_admin(service(), user.email)
    secret = commands.enroll_totp(guest(), user.email, PASSWORD).secret
    settings.LOGIN_FAILURE_LIMIT = 2
    for _ in range(2):
        with pytest.raises(ValidationError):
            commands.confirm_totp(guest(), user.email, PASSWORD, "wrong0")

    with pytest.raises(RateLimited):
        commands.confirm_totp(guest(), user.email, PASSWORD, code(secret))


@pytest.mark.django_db
def test_revoked_admin_cannot_read_foreign_events():
    admin, target = admin_actor(), make_user()
    commands.assign_role(admin, target.uuid, "admin", None)
    session = login(target, enroll(target))
    assert audit.events_for(actor_of(session), ObjectRef(USER, uuid4())) == ()

    commands.revoke_role(admin, target.uuid, "admin", None)

    with pytest.raises(Forbidden):
        audit.events_for(actor_of(session), ObjectRef(USER, uuid4()))


@pytest.mark.django_db
def test_roles_are_managed_under_app_role():
    with transaction.atomic():
        with connection.cursor() as cur:
            cur.execute("SET LOCAL ROLE edu_app")
        admin, target = admin_actor(), make_user()
        commands.assign_role(admin, target.uuid, "teacher", None)
        commands.revoke_role(admin, target.uuid, "teacher", None)
        with connection.cursor() as cur:
            cur.execute("RESET ROLE")

    assert RoleAssignment.objects.get(user=target).revoked_at is not None


@contextmanager
def broken_audit():
    with connection.cursor() as cur:
        cur.execute("ALTER TABLE audit_auditevent ADD CONSTRAINT broken CHECK (false) NOT VALID")
    try:
        yield
    finally:
        with connection.cursor() as cur:
            cur.execute("ALTER TABLE audit_auditevent DROP CONSTRAINT broken")


def prepare_assign():
    admin, target = admin_actor(), make_user()
    return (
        lambda: commands.assign_role(admin, target.uuid, "teacher", None),
        lambda: (RoleAssignment.objects.filter(user=target).count(), User.objects.get(pk=target.pk).is_staff_account),
    )


def prepare_revoke():
    admin, target = admin_actor(), make_user()
    commands.assign_role(admin, target.uuid, "teacher", None)
    return (
        lambda: commands.revoke_role(admin, target.uuid, "teacher", None),
        lambda: RoleAssignment.objects.get(user=target).revoked_at,
    )


def prepare_bootstrap():
    user = make_user()
    return lambda: commands.bootstrap_admin(service(), user.email), lambda: RoleAssignment.objects.count()


def prepare_enroll():
    user = make_user()
    commands.bootstrap_admin(service(), user.email)
    return lambda: commands.enroll_totp(guest(), user.email, PASSWORD), lambda: TotpDevice.objects.count()


def prepare_confirm():
    user = make_user()
    commands.bootstrap_admin(service(), user.email)
    secret = commands.enroll_totp(guest(), user.email, PASSWORD).secret
    return (
        lambda: commands.confirm_totp(guest(), user.email, PASSWORD, code(secret)),
        lambda: TotpDevice.objects.get().confirmed_at,
    )


def prepare_authenticate():
    user, secret = make_admin()
    return lambda: login(user, secret), lambda: TotpDevice.objects.get().last_used_step


# F-AUD-01, F-AUD-02 для команд identity
@pytest.mark.parametrize(
    "prepare",
    [prepare_assign, prepare_revoke, prepare_bootstrap, prepare_enroll, prepare_confirm, prepare_authenticate],
)
def test_audit_failure_rolls_back_the_change(committed, prepare):
    call, state = prepare()
    before = state()

    with broken_audit(), pytest.raises(IntegrityError):
        call()

    assert state() == before


def test_confirm_loses_to_new_enrollment(committed):
    user = make_user()
    commands.bootstrap_admin(service(), user.email)
    secret = commands.enroll_totp(guest(), user.email, PASSWORD).secret

    outcome, _ = against_uncommitted(
        "UPDATE identity_totpdevice SET secret_encrypted = 'replaced' WHERE user_id = %s",
        [user.pk],
        lambda: commands.confirm_totp(guest(), user.email, PASSWORD, code(secret)),
    )

    assert outcome == "Conflict"
    assert TotpDevice.objects.get().confirmed_at is None


def test_concurrent_confirmations_confirm_once(committed):
    user = make_user()
    commands.bootstrap_admin(service(), user.email)
    value = code(commands.enroll_totp(guest(), user.email, PASSWORD).secret)

    outcomes = race(lambda i: commands.confirm_totp(guest(), user.email, PASSWORD, value))

    assert results(outcomes) == ["Conflict", "ok"]


def test_concurrent_enrollments_keep_one_device(committed):
    user = make_user()
    commands.bootstrap_admin(service(), user.email)

    outcomes = race(lambda i: commands.enroll_totp(guest(), user.email, PASSWORD))

    assert results(outcomes) == ["ok", "ok"]
    assert TotpDevice.objects.count() == 1


def test_concurrent_revocations_revoke_once(committed):
    admin, target = admin_actor(), make_user()
    commands.assign_role(admin, target.uuid, "teacher", None)

    outcomes = race(lambda i: commands.revoke_role(admin, target.uuid, "teacher", None))

    assert results(outcomes) == ["Conflict", "ok"]
    assert RoleAssignment.objects.filter(user=target, revoked_at=None).count() == 0
