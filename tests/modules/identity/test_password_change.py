"""Смена своего пароля из настроек (WORK-M1A-024)."""

from uuid import uuid4

import pytest
from django.db import connection
from people import PASSWORD, actor, code, guest, make_admin, make_user

from modules.audit import queries as audit
from modules.audit.contracts import USER, ObjectRef
from modules.identity import commands, queries
from modules.identity.exceptions import Conflict, RateLimited, Unauthenticated, ValidationError
from modules.identity.models import PasswordResetToken, RoleAssignment, User
from shared.actor import ActorContext

pytestmark = pytest.mark.django_db

NEW = "sovsem-novyj-parol-77"


def signed(user, mfa=False):
    return ActorContext(
        user_uuid=user.uuid,
        correlation_id=uuid4(),
        session_epoch=user.session_epoch,
        mfa_passed=mfa,
        client_addr=str(uuid4()),
    )


def events(user):
    return list(audit.events_for(actor("admin"), ObjectRef(USER, user.uuid)))


def assert_unchanged(user):
    stored = User.objects.get(pk=user.pk)
    assert stored.check_password(PASSWORD)
    assert stored.session_epoch == user.session_epoch
    assert "password.changed" not in [e.action for e in events(user)]


def test_the_password_changes_and_other_sessions_die():
    user = make_user()
    who = signed(user)

    epoch = commands.change_password(who, PASSWORD, NEW, "")

    stored = User.objects.get(pk=user.pk)
    assert stored.check_password(NEW) and not stored.check_password(PASSWORD)
    assert epoch == stored.session_epoch == user.session_epoch + 1
    old = {"user_uuid": str(user.uuid), "session_epoch": user.session_epoch}
    with pytest.raises(Unauthenticated):
        queries.get_actor(old)
    assert queries.get_actor(old | {"session_epoch": epoch}).user_uuid == user.uuid
    assert "password.changed" in [e.action for e in events(user)]


def test_passwords_are_not_audited():
    user = make_user()

    commands.change_password(signed(user), PASSWORD, NEW, "")

    dump = " ".join(f"{e.reason} {e.data}" for e in events(user))
    assert PASSWORD not in dump and NEW not in dump


@pytest.mark.parametrize("current", ["ne-tot-parol-123", "", None, "x" * 500])
def test_a_wrong_current_password_changes_nothing(current):
    user = make_user()

    with pytest.raises(ValidationError):
        commands.change_password(signed(user), current, NEW, "")

    assert_unchanged(user)


@pytest.mark.parametrize("new", ["korotko", "123456789012", "x" * 500, PASSWORD, None])
def test_a_bad_new_password_changes_nothing(new):
    user = make_user()

    with pytest.raises(ValidationError):
        commands.change_password(signed(user), PASSWORD, new, "")

    assert_unchanged(user)


def test_guessing_is_limited_even_for_the_right_password(settings):
    settings.LOGIN_FAILURE_LIMIT = 2
    user = make_user()
    for _ in range(2):
        with pytest.raises(ValidationError):
            commands.change_password(signed(user), "ne-tot-parol-123", NEW, "")

    with pytest.raises(RateLimited):
        commands.change_password(signed(user), PASSWORD, NEW, "")

    assert_unchanged(user)


def test_successful_changes_do_not_use_up_the_limit(settings):
    settings.LOGIN_FAILURE_LIMIT = 1
    user = make_user()

    commands.change_password(signed(user), PASSWORD, NEW, "")
    user.refresh_from_db()
    commands.change_password(signed(user), NEW, PASSWORD, "")


def test_unused_reset_links_stop_working():
    user, issuer = make_user(), make_user()
    RoleAssignment.objects.create(user=issuer, role="teacher", granted_by=issuer)
    reset = commands.issue_password_reset(actor("teacher", user=issuer.uuid), user.uuid)

    commands.change_password(signed(user), PASSWORD, NEW, "")

    with pytest.raises(Conflict):
        commands.reset_password(guest(), reset.token, "eshche-odin-parol-5")
    assert PasswordResetToken.objects.get().used_at is None


@pytest.mark.parametrize("totp", ["", "000000", None])
def test_staff_need_a_totp_code(totp):
    user, _ = make_admin()
    user.refresh_from_db()

    with pytest.raises(ValidationError):
        commands.change_password(signed(user, mfa=True), PASSWORD, NEW, totp)

    assert_unchanged(user)


def test_staff_change_with_a_code_that_works_once():
    user, secret = make_admin()
    user.refresh_from_db()
    value = code(secret)

    commands.change_password(signed(user, mfa=True), PASSWORD, NEW, value)

    user.refresh_from_db()
    assert user.check_password(NEW)
    with pytest.raises(ValidationError):
        commands.change_password(signed(user, mfa=True), NEW, PASSWORD, value)


def test_a_guest_a_dead_session_and_a_blocked_user_are_refused():
    user = make_user()
    stale = signed(user)
    User.objects.filter(pk=user.pk).update(session_epoch=user.session_epoch + 1)

    for who in (guest(), stale):
        with pytest.raises(Unauthenticated):
            commands.change_password(who, PASSWORD, NEW, "")

    User.objects.filter(pk=user.pk).update(status=User.Status.BLOCKED)
    user.refresh_from_db()
    with pytest.raises(Unauthenticated):
        commands.change_password(signed(user), PASSWORD, NEW, "")
    assert User.objects.get(pk=user.pk).check_password(PASSWORD)


def test_the_application_role_has_the_rights_for_it():
    user = make_user()
    with connection.cursor() as cur:
        cur.execute("SET LOCAL ROLE edu_app")

    commands.change_password(signed(user), PASSWORD, NEW, "")

    with connection.cursor() as cur:
        cur.execute("RESET ROLE")


def test_staff_cannot_probe_the_password_without_a_code():
    user, _ = make_admin()
    user.refresh_from_db()

    with pytest.raises(ValidationError, match="неверный пароль или код"):
        commands.change_password(signed(user, mfa=True), PASSWORD, PASSWORD, "000000")
