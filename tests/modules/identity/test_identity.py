import logging
from dataclasses import replace
from datetime import timedelta
from uuid import uuid4

import pytest
from django.db import IntegrityError, connection
from support import (
    PASSWORD,
    STAFF_ACTOR,
    actions,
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

from modules.audit import queries as audit
from modules.audit.contracts import ObjectRef
from modules.identity import commands, queries
from modules.identity.contracts import Scope
from modules.identity.exceptions import (
    Conflict,
    Forbidden,
    NotFound,
    RateLimited,
    Unauthenticated,
    ValidationError,
)
from modules.identity.models import LoginThrottle, RoleAssignment, TotpDevice, User

pytestmark = pytest.mark.django_db


# AC-001-01
def test_registration_creates_account_without_roles(mailoutbox):
    address = email()

    assert commands.register(guest(), address.upper(), PASSWORD, "Иван Тестов") is None

    user = User.objects.get(email=address)
    assert (user.status, user.is_staff_account, user.full_name) == ("active", False, "Иван Тестов")
    assert not RoleAssignment.objects.filter(user=user).exists()
    assert actions(user) == ["user.registered"]
    assert mailoutbox == []


def test_audit_failure_is_not_reported_as_taken_email():
    with connection.cursor() as cur:
        cur.execute("ALTER TABLE audit_auditevent ADD CONSTRAINT broken CHECK (false) NOT VALID")

    with pytest.raises(IntegrityError):
        commands.register(guest(), email(), PASSWORD, "Имя")

    assert not User.objects.exists()


# AC-001-07
def test_taken_email_gets_the_same_answer():
    user = make_user()

    assert commands.register(guest(), user.email.upper(), "drugoj-parol-77", "Другой") is None

    assert User.objects.count() == 1
    assert User.objects.get().password == user.password
    assert actions(user) == ["user.registered"]


@pytest.mark.parametrize(
    ("address", "password", "name"),
    [
        ("not-an-email", PASSWORD, "Имя"),
        ("a" * 250 + "@example.test", PASSWORD, "Имя"),
        ("user@example.test", "short1", "Имя"),
        ("user@example.test", "12345678901", "Имя"),
        ("user@example.test", "password123", "Имя"),
        ("user@example.test", "p" * 5000, "Имя"),
        ("user@example.test", PASSWORD, "   "),
        ("user@example.test", PASSWORD, "я" * 201),
        ("user@example.test", PASSWORD, "a\x00b"),
    ],
)
def test_registration_validates_input(address, password, name):
    with pytest.raises(ValidationError):
        commands.register(guest(), address, password, name)

    assert not User.objects.exists()


def test_student_logs_in_without_totp():
    user = make_user()

    data = commands.authenticate(guest(), user.email.upper(), PASSWORD, "")

    assert (data.user_uuid, data.session_epoch, data.mfa_passed) == (user.uuid, 1, False)
    actor = actor_of(data)
    assert (actor.user_uuid, actor.roles, actor.mfa_passed) == (user.uuid, (), False)
    assert "user.authenticated" in actions(user)


@pytest.mark.parametrize(("known", "password"), [(True, "ne-tot-parol-1"), (False, PASSWORD)])
def test_wrong_credentials(known, password):
    address = make_user().email if known else email()

    with pytest.raises(Unauthenticated):
        commands.authenticate(guest(), address, password, "")


# AC-001-10
@pytest.mark.parametrize("totp", ["", "000000", "abcdef"])
def test_staff_needs_valid_totp(totp):
    user, secret = make_admin()
    if totp == code(secret):
        totp = "999999"

    with pytest.raises(Unauthenticated):
        commands.authenticate(guest(), user.email, PASSWORD, totp)


def test_staff_without_device_cannot_log_in():
    user = make_user()
    commands.bootstrap_admin(service(), user.email)

    with pytest.raises(Unauthenticated):
        login(user)


@pytest.mark.parametrize("command", [commands.assign_role, commands.revoke_role])
def test_staff_without_mfa_cannot_manage_roles(command):
    actor = replace(admin_actor(), mfa_passed=False)
    target = make_user()

    with pytest.raises(Forbidden):
        command(actor, target.uuid, "teacher", None)

    assert not RoleAssignment.objects.filter(user=target).exists()


# F-IAM-05
@pytest.mark.parametrize("command", [commands.assign_role, commands.revoke_role])
@pytest.mark.parametrize("role", [None, "teacher"])
def test_only_admin_manages_roles(command, role):
    admin = admin_actor()
    target = make_user()
    commands.assign_role(admin, target.uuid, "content", None)
    other = make_user()
    if role:
        commands.assign_role(admin, other.uuid, role, None)
        actor = actor_of(login(other, enroll(other)))
    else:
        actor = actor_of(login(other))

    with pytest.raises(Forbidden):
        command(actor, target.uuid, "content", None)

    assert RoleAssignment.objects.filter(user=target, revoked_at=None).count() == 1


@pytest.mark.parametrize("command", [commands.assign_role, commands.revoke_role])
def test_guest_cannot_manage_roles(command):
    with pytest.raises(Forbidden):
        command(guest(), make_user().uuid, "admin", None)


def test_assign_and_revoke_role():
    admin = admin_actor()
    target = make_user()
    scope = Scope("offering", uuid4())

    commands.assign_role(admin, target.uuid, "teacher", scope)

    target.refresh_from_db()
    row = RoleAssignment.objects.get(user=target)
    assert (target.is_staff_account, row.scope_uuid, row.granted_by.uuid) == (True, scope.uuid, admin.user_uuid)
    with pytest.raises(Conflict):
        commands.assign_role(admin, target.uuid, "teacher", scope)
    commands.assign_role(admin, target.uuid, "teacher", Scope("offering", uuid4()))

    commands.revoke_role(admin, target.uuid, "teacher", scope)

    row.refresh_from_db()
    assert row.revoked_at is not None
    with pytest.raises(Conflict):
        commands.revoke_role(admin, target.uuid, "teacher", scope)
    commands.assign_role(admin, target.uuid, "teacher", scope)
    assert actions(target)[1:] == ["role.assigned", "role.assigned", "role.revoked", "role.assigned"]
    assert audit.events_for(STAFF_ACTOR, ObjectRef("user", target.uuid))[1].actor_uuid == admin.user_uuid


@pytest.mark.parametrize(
    ("role", "scope"),
    [("student", None), ("", None), ("teacher", Scope("", uuid4())), ("teacher", Scope("offering", "x"))],
)
def test_role_input_is_validated(role, scope):
    with pytest.raises(ValidationError):
        commands.assign_role(admin_actor(), make_user().uuid, role, scope)


def test_role_for_unknown_user():
    with pytest.raises(NotFound):
        commands.assign_role(admin_actor(), uuid4(), "teacher", None)


# AC-001-06, AC-001-14
def test_revoked_role_stops_working_in_open_session():
    admin = admin_actor()
    target = make_user()
    commands.assign_role(admin, target.uuid, "admin", None)
    session = login(target, enroll(target))
    assert actor_of(session).has_role("admin")

    commands.revoke_role(admin, target.uuid, "admin", None)

    actor = actor_of(session)
    assert actor.roles == ()
    with pytest.raises(Forbidden):
        commands.assign_role(actor, target.uuid, "admin", None)


def test_new_role_does_not_give_mfa_to_open_session():
    admin = admin_actor()
    target = make_user()
    session = login(target)

    commands.assign_role(admin, target.uuid, "admin", None)

    with pytest.raises(Forbidden):
        commands.assign_role(actor_of(session), target.uuid, "teacher", None)


# F-IAM-08
@pytest.mark.parametrize("change", [{"session_epoch": 2}, {"status": "blocked"}])
def test_old_session_is_rejected(change):
    user = make_user()
    session = login(user)

    User.objects.filter(pk=user.pk).update(**change)

    with pytest.raises(Unauthenticated):
        actor_of(session)


def test_blocked_user_cannot_log_in():
    user = make_user()
    User.objects.filter(pk=user.pk).update(status="blocked")

    with pytest.raises(Unauthenticated):
        login(user)


@pytest.mark.parametrize(
    "session",
    [{}, {"user_uuid": "x", "session_epoch": 1}, {"user_uuid": str(uuid4()), "session_epoch": 1}],
)
def test_unknown_session_is_rejected(session):
    with pytest.raises(Unauthenticated):
        queries.get_actor(session)


# F-IAM-06
def test_bootstrap_admin_only_while_there_is_none():
    first, second = make_user(), make_user()

    commands.bootstrap_admin(service(), first.email)

    first.refresh_from_db()
    assert first.is_staff_account
    assert RoleAssignment.objects.get(user=first).granted_by is None
    assert actions(first)[-1] == "role.bootstrapped"
    with pytest.raises(Conflict):
        commands.bootstrap_admin(service(), second.email)
    assert not RoleAssignment.objects.filter(user=second).exists()


def test_bootstrap_admin_needs_registered_user():
    with pytest.raises(NotFound):
        commands.bootstrap_admin(service(), email())


# F-IAM-01
def test_totp_step_is_accepted_once():
    user, secret = make_admin()
    value = code(secret)

    commands.authenticate(guest(), user.email, PASSWORD, value)

    with pytest.raises(Unauthenticated):
        commands.authenticate(guest(), user.email, PASSWORD, value)


def test_confirming_code_cannot_be_reused_for_login():
    user = make_user()
    commands.bootstrap_admin(service(), user.email)
    secret = commands.enroll_totp(guest(), user.email, PASSWORD).secret
    value = code(secret)
    commands.confirm_totp(guest(), user.email, PASSWORD, value)

    with pytest.raises(Unauthenticated):
        commands.authenticate(guest(), user.email, PASSWORD, value)


# F-IAM-07
def test_confirmed_device_cannot_be_replaced_by_password():
    user, _ = make_admin()
    stored = TotpDevice.objects.get(user=user).secret_encrypted

    with pytest.raises(Conflict):
        commands.enroll_totp(guest(), user.email, PASSWORD)
    with pytest.raises(Conflict):
        commands.confirm_totp(guest(), user.email, PASSWORD, "000000")

    assert TotpDevice.objects.get(user=user).secret_encrypted == stored


def test_unconfirmed_device_is_replaced():
    user = make_user()
    commands.bootstrap_admin(service(), user.email)
    old = commands.enroll_totp(guest(), user.email, PASSWORD).secret
    new = commands.enroll_totp(guest(), user.email, PASSWORD)

    assert new.secret != old and new.uri.startswith("otpauth://totp/")
    with pytest.raises(ValidationError):
        commands.confirm_totp(guest(), user.email, PASSWORD, "wrong0")
    commands.confirm_totp(guest(), user.email, PASSWORD, code(new.secret))
    assert actions(user)[-2:] == ["totp.enrolled", "totp.confirmed"]


@pytest.mark.parametrize(("staff", "password"), [(False, PASSWORD), (True, "ne-tot-parol-1")])
def test_enroll_needs_staff_and_password(staff, password):
    user = make_user()
    if staff:
        commands.bootstrap_admin(service(), user.email)

    with pytest.raises(Unauthenticated):
        commands.enroll_totp(guest(), user.email, password)

    assert not TotpDevice.objects.exists()


def test_confirm_without_enrollment():
    user = make_user()
    commands.bootstrap_admin(service(), user.email)

    with pytest.raises(Conflict):
        commands.confirm_totp(guest(), user.email, PASSWORD, "000000")


# F-IAM-11
def test_stored_password_and_secret_are_protected():
    user, secret = make_admin()

    with connection.cursor() as cur:
        cur.execute("SELECT password_hash FROM identity_user WHERE id = %s", [user.pk])
        password_hash = cur.fetchone()[0]
        cur.execute("SELECT secret_encrypted FROM identity_totpdevice WHERE user_id = %s", [user.pk])
        stored = cur.fetchone()[0]

    assert password_hash.startswith("argon2$argon2id$")
    assert PASSWORD not in password_hash
    assert secret not in stored


# AC-001-11
def test_login_failures_are_limited(settings, caplog):
    settings.LOGIN_FAILURE_LIMIT = 3
    user, secret = make_admin()
    LoginThrottle.objects.all().delete()
    caplog.set_level(logging.DEBUG)
    for _ in range(2):
        with pytest.raises(Unauthenticated):
            commands.authenticate(guest(), user.email, "ne-tot-parol-1", "111111")
    with pytest.raises(Unauthenticated):
        commands.authenticate(guest(), user.email.upper(), PASSWORD, "222222")

    value = code(secret)
    for _ in range(2):
        with pytest.raises(RateLimited):
            commands.authenticate(guest("10.9.9.9"), user.email, PASSWORD, value)
    with pytest.raises(RateLimited):
        commands.enroll_totp(guest(), user.email, PASSWORD)

    logged = caplog.text
    for hidden in (PASSWORD, "ne-tot-parol-1", "111111", "222222", value, secret):
        assert hidden not in logged
    # кроме счётчика email есть счётчики адресов, событие на все должно быть одно
    rows = LoginThrottle.objects.all()
    events = [e for row in rows for e in audit.events_for(STAFF_ACTOR, ObjectRef("login_throttle", row.uuid))]
    assert [(e.action, dict(e.data)) for e in events] == [("throttle.limited", {"kind": "login"})]
    assert not any(user.email in row.key for row in rows)


def test_successful_logins_do_not_use_the_limit(settings):
    settings.LOGIN_FAILURE_LIMIT = 2
    user = make_user()

    for _ in range(5):
        login(user)


def test_limit_expires_with_the_window(settings):
    settings.LOGIN_FAILURE_LIMIT = 1
    user = make_user()
    with pytest.raises(Unauthenticated):
        commands.authenticate(guest(), user.email, "ne-tot-parol-1", "")
    with pytest.raises(RateLimited):
        login(user)

    for row in LoginThrottle.objects.all():
        row.window_started_at -= timedelta(seconds=settings.THROTTLE_WINDOW)
        row.save()

    login(user)


def test_registrations_are_limited_per_address(settings):
    settings.REGISTER_LIMIT = 2
    taken = make_user(addr="10.0.0.7").email
    commands.register(guest("10.0.0.7"), taken, PASSWORD, "Имя")

    with pytest.raises(RateLimited):
        commands.register(guest("10.0.0.7"), email(), PASSWORD, "Имя")

    commands.register(guest("10.0.0.8"), email(), PASSWORD, "Имя")
    assert User.objects.count() == 2
