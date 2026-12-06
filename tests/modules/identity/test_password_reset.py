from datetime import timedelta
from uuid import uuid4

import pytest
from django.db import ProgrammingError, connection, transaction
from django.utils import timezone
from people import PASSWORD, actor, guest, make_user

from modules.audit import queries as audit
from modules.audit.contracts import USER, ObjectRef
from modules.identity import commands, queries
from modules.identity.exceptions import Conflict, Forbidden, NotFound, Unauthenticated, ValidationError
from modules.identity.models import PasswordResetToken, RoleAssignment, User

pytestmark = pytest.mark.django_db

NEW_PASSWORD = "sovsem-novyj-parol-77"


def teacher():
    user = make_user()
    RoleAssignment.objects.create(user=user, role="teacher", granted_by=user)
    return actor("teacher", user=user.uuid)


def admin():
    return actor("admin", user=make_user().uuid)


def staff_account():
    user = make_user()
    RoleAssignment.objects.create(user=user, role="teacher", granted_by=user)
    User.objects.filter(pk=user.pk).update(is_staff_account=True)
    return user


def issue(student=None):
    student = student or make_user()
    return student, commands.issue_password_reset(teacher(), student.uuid)


def events(user):
    return [e.action for e in audit.events_for(actor("admin"), ObjectRef(USER, user.uuid))]


# F-RST-01
def test_teacher_issues_token_for_student():
    student, reset = issue()

    row = PasswordResetToken.objects.get()
    assert reset.token not in (row.token_hash, str(row.uuid))
    assert len(reset.token) >= 43
    assert abs(row.expires_at - row.created_at - timedelta(hours=24)) < timedelta(seconds=5)
    assert reset.expires_at == row.expires_at
    assert "password.reset_issued" in events(student)


def test_token_is_never_stored_or_audited():
    student, reset = issue()

    dump = " ".join(str(v) for v in PasswordResetToken.objects.values())
    dump += " ".join(str(e.data) for e in audit.events_for(actor("admin"), ObjectRef(USER, student.uuid)))
    assert reset.token not in dump


# F-RST-03
def test_admin_issues_token_for_staff_account():
    staff = staff_account()

    reset = commands.issue_password_reset(admin(), staff.uuid)

    assert reset.token
    assert "password.reset_issued" in events(staff)


# F-RST-04
@pytest.mark.parametrize(
    "who", [actor(), actor("content"), actor("teacher", mfa=False), actor("admin", mfa=False), guest()]
)
def test_only_staff_with_mfa_issues_token(who):
    with pytest.raises(Forbidden):
        commands.issue_password_reset(who, make_user().uuid)

    assert not PasswordResetToken.objects.exists()


# F-RST-05
def test_roles_do_not_cross_account_kinds():
    staff = staff_account()

    with pytest.raises(Forbidden):
        commands.issue_password_reset(teacher(), staff.uuid)
    with pytest.raises(Forbidden):
        commands.issue_password_reset(admin(), make_user().uuid)

    assert not PasswordResetToken.objects.exists()


def test_unknown_user_is_not_found():
    with pytest.raises(NotFound):
        commands.issue_password_reset(teacher(), uuid4())


# F-RST-06
def test_reset_changes_password_and_revokes_sessions():
    student, reset = issue()
    old_session = commands.authenticate(guest(), student.email, PASSWORD, "").to_session()

    commands.reset_password(guest(), reset.token, NEW_PASSWORD)

    with pytest.raises(Unauthenticated):
        queries.get_actor(old_session)
    with pytest.raises(Unauthenticated):
        commands.authenticate(guest(), student.email, PASSWORD, "")
    assert commands.authenticate(guest(), student.email, NEW_PASSWORD, "").session_epoch == 2
    assert PasswordResetToken.objects.get().used_at is not None
    assert events(student).count("password.reset_issued") == 1
    assert events(student).count("password.reset_used") == 1


# F-RST-07
def test_bad_tokens_give_one_refusal():
    student, reset = issue()
    used_student, used = issue()
    commands.reset_password(guest(), used.token, NEW_PASSWORD)
    old_student, old = issue()
    PasswordResetToken.objects.filter(user=old_student).update(expires_at=timezone.now() - timedelta(seconds=1))
    blocked_student, blocked = issue()
    User.objects.filter(pk=blocked_student.pk).update(status="blocked")
    messages = set()

    for token in ["", "x" * 10, None, 42, uuid4().hex, used.token, old.token, blocked.token]:
        with pytest.raises(Conflict) as err:
            commands.reset_password(guest(), token, NEW_PASSWORD)
        messages.add(str(err.value))

    assert len(messages) == 1
    assert commands.authenticate(guest(), student.email, PASSWORD, "")
    assert commands.authenticate(guest(), old_student.email, PASSWORD, "")


def test_token_expires_after_24_hours():
    student, reset = issue()
    PasswordResetToken.objects.update(expires_at=timezone.now() + timedelta(seconds=30))

    commands.reset_password(guest(), reset.token, NEW_PASSWORD)

    assert commands.authenticate(guest(), student.email, NEW_PASSWORD, "")


# F-RST-08
@pytest.mark.parametrize("password", ["short", "12345678901234", "a" * 129, None, 5])
def test_weak_password_keeps_token_valid(password):
    student, reset = issue()

    with pytest.raises(ValidationError):
        commands.reset_password(guest(), reset.token, password)

    assert PasswordResetToken.objects.get().used_at is None
    commands.reset_password(guest(), reset.token, NEW_PASSWORD)


# F-RST-09
def test_new_token_closes_the_previous_one():
    student, first = issue()
    second = commands.issue_password_reset(teacher(), student.uuid)

    with pytest.raises(Conflict):
        commands.reset_password(guest(), first.token, NEW_PASSWORD)
    commands.reset_password(guest(), second.token, NEW_PASSWORD)


def test_token_is_used_once():
    student, reset = issue()
    commands.reset_password(guest(), reset.token, NEW_PASSWORD)

    with pytest.raises(Conflict):
        commands.reset_password(guest(), reset.token, "drugoj-parol-9876")

    assert commands.authenticate(guest(), student.email, NEW_PASSWORD, "")


# F-RST-13
def test_failed_audit_changes_nothing(monkeypatch):
    student, reset = issue()
    other, second = issue()

    def broken(*args, **kwargs):
        raise RuntimeError("audit is down")

    monkeypatch.setattr(commands.audit, "record", broken)

    with pytest.raises(RuntimeError):
        commands.reset_password(guest(), second.token, NEW_PASSWORD)
    with pytest.raises(RuntimeError):
        commands.issue_password_reset(teacher(), student.uuid)

    monkeypatch.undo()
    assert PasswordResetToken.objects.filter(used_at__isnull=False).count() == 0
    assert PasswordResetToken.objects.filter(user=student).count() == 1
    assert commands.authenticate(guest(), other.email, PASSWORD, "")


# find_account
def test_find_account_by_email_for_staff():
    student = make_user()

    for who in (teacher(), admin()):
        assert queries.find_account(who, f" {student.email.upper()} ") == student.uuid
    with pytest.raises(NotFound):
        queries.find_account(teacher(), "nobody@example.test")


@pytest.mark.parametrize(
    "who", [actor(), actor("content"), actor("teacher", mfa=False), actor("admin", mfa=False), guest()]
)
def test_only_staff_finds_account(who):
    with pytest.raises(Forbidden):
        queries.find_account(who, make_user().email)


def test_application_role_never_deletes_tokens():
    student = make_user()
    issuer = teacher()
    with connection.cursor() as cur:
        cur.execute("SET LOCAL ROLE edu_app")

    reset = commands.issue_password_reset(issuer, student.uuid)
    commands.reset_password(guest(), reset.token, NEW_PASSWORD)

    with pytest.raises(ProgrammingError, match="permission denied"), transaction.atomic():
        with connection.cursor() as cur:
            cur.execute("DELETE FROM identity_passwordresettoken")


def test_user_blocked_after_the_token_check_is_not_reset(monkeypatch):
    student, reset = issue()
    row = PasswordResetToken.objects.get(user=student)
    User.objects.filter(pk=student.pk).update(status="blocked")
    monkeypatch.setattr(commands, "_live_token", lambda token: row)

    with pytest.raises(Conflict):
        commands.reset_password(guest(), reset.token, NEW_PASSWORD)

    assert PasswordResetToken.objects.get().used_at is None
    assert User.objects.get(pk=student.pk).session_epoch == 1
