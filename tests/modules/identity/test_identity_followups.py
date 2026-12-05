import time
from datetime import timedelta
from io import StringIO

import pytest
from django.contrib.sessions.models import Session
from django.core.management import CommandError, call_command
from django.test import Client
from django.utils import timezone
from foundation.helpers import run
from support import PASSWORD, STAFF_ACTOR, code, email, guest, make_admin, make_user

from modules.audit import queries as audit
from modules.audit.contracts import ObjectRef
from modules.identity import commands
from modules.identity.exceptions import RateLimited, Unauthenticated, ValidationError
from modules.identity.models import LoginThrottle, RoleAssignment, TotpDevice, User

pytestmark = pytest.mark.django_db
ADDR = "10.7.7.7"


def fail_login(addr, address=None):
    with pytest.raises(Unauthenticated):
        commands.authenticate(guest(addr), address or email(), "ne-tot-parol-1", "")


# N6
def test_failed_logins_are_limited_per_address(settings):
    settings.LOGIN_ADDR_LIMIT = 3
    user = make_user()
    for _ in range(3):
        fail_login(ADDR)

    for _ in range(2):
        with pytest.raises(RateLimited):
            commands.authenticate(guest(ADDR), user.email, PASSWORD, "")

    commands.authenticate(guest("10.7.7.8"), user.email, PASSWORD, "")
    limited = [row for row in LoginThrottle.objects.all() if row.count > 3]
    events = audit.events_for(STAFF_ACTOR, ObjectRef("login_throttle", limited[0].uuid))
    assert [(e.action, dict(e.data)) for e in events] == [("throttle.limited", {"kind": "login_addr"})]
    assert ADDR not in limited[0].key


def test_successful_logins_do_not_use_the_address_limit(settings):
    settings.LOGIN_ADDR_LIMIT = 2
    user = make_user()

    for _ in range(5):
        commands.authenticate(guest(ADDR), user.email, PASSWORD, "")


@pytest.mark.parametrize("command", ["enroll_totp", "confirm_totp"])
def test_totp_commands_share_the_address_limit(settings, command):
    settings.LOGIN_ADDR_LIMIT = 2
    for _ in range(2):
        fail_login(ADDR)
    args = ["ne-tot-parol-1"] if command == "enroll_totp" else ["ne-tot-parol-1", "111111"]

    with pytest.raises(RateLimited):
        getattr(commands, command)(guest(ADDR), email(), *args)


# N5
@pytest.mark.parametrize("answer", ["", "n", "нет"])
def test_bootstrap_command_needs_confirmation(monkeypatch, answer):
    user = make_user()
    prompts = []
    monkeypatch.setattr("builtins.input", lambda text="": prompts.append(text) or answer)
    out = StringIO()

    with pytest.raises(CommandError, match="aborted"):
        call_command("bootstrap_admin", user.email, stdout=out)

    shown = out.getvalue() + "".join(prompts)
    assert user.full_name in shown
    assert user.created_at.strftime("%Y-%m-%d") in shown
    assert not RoleAssignment.objects.exists()


@pytest.mark.parametrize("answer", ["y", "Да"])
def test_bootstrap_command_assigns_after_confirmation(monkeypatch, answer):
    user = make_user()
    monkeypatch.setattr("builtins.input", lambda text="": answer)

    call_command("bootstrap_admin", user.email.upper(), stdout=StringIO())

    assert RoleAssignment.objects.get().user == user


def test_bootstrap_command_without_terminal_is_aborted(monkeypatch):
    user = make_user()

    def closed(text=""):
        raise EOFError

    monkeypatch.setattr("builtins.input", closed)

    with pytest.raises(CommandError, match="aborted"):
        call_command("bootstrap_admin", user.email, stdout=StringIO())


# N9
def sign_in(user, secret=""):
    client = Client(HTTP_HOST="localhost")
    data = {"email": user.email, "password": PASSWORD, "totp": code(secret) if secret else ""}
    assert client.post("/login", data, secure=True).status_code == 302
    return client


def stored(client):
    return Session.objects.get(session_key=client.session.session_key)


def lifetime(client):
    return (stored(client).expire_date - timezone.now()).total_seconds()


def test_staff_session_expires_when_idle():
    client = sign_in(*make_admin())

    assert 1700 < lifetime(client) <= 1800
    Session.objects.update(expire_date=timezone.now() - timedelta(seconds=1))
    assert "_auth_user_id" not in client.session


def test_staff_requests_extend_the_session():
    client = sign_in(*make_admin())
    Session.objects.update(expire_date=timezone.now() + timedelta(seconds=60))

    client.get("/login", secure=True)

    assert lifetime(client) > 1700


def test_student_session_keeps_default_lifetime():
    client = sign_in(make_user())

    client.get("/login", secure=True)

    assert lifetime(client) > timedelta(days=13).total_seconds()


def test_wsgi_logs_errors_without_exception_text():
    script = """
import logging, config.wsgi
try:
    raise ValueError("marker-" + "private")
except ValueError:
    logging.getLogger("django.request").error("Internal Server Error: %s", "/x", exc_info=True)
"""
    res = run("-c", script)

    assert res.returncode == 0, res.stderr
    assert "Internal Server Error: /x" in res.stderr and "ValueError" in res.stderr
    assert "marker-private" not in res.stderr


# R1
def test_ready_with_session_cookie_and_no_database():
    script = """
import django
django.setup()
from django.test import Client
client = Client(HTTP_HOST="localhost", raise_request_exception=False)
client.cookies["sessionid"] = "x" * 32
print(client.get("/health/ready").status_code)
"""
    res = run("-c", script, env={"POSTGRES_PORT": "1"})

    assert res.stdout.strip() == "503", res.stderr


def started(client, seconds_ago):
    session = client.session
    session["authenticated_at"] = time.time() - seconds_ago
    session.save()


# R2
def test_staff_session_has_absolute_limit(settings):
    settings.STAFF_SESSION_LIMIT = 3600
    client = sign_in(*make_admin())
    started(client, 3500)

    client.get("/login", secure=True)

    assert 0 < lifetime(client) <= 100


def test_staff_session_past_the_limit_is_closed(settings):
    settings.STAFF_SESSION_LIMIT = 3600
    client = sign_in(*make_admin())
    started(client, 3601)

    client.get("/login", secure=True)

    assert "_auth_user_id" not in client.session


def test_new_login_restarts_the_limit(settings):
    settings.STAFF_SESSION_LIMIT = 3600
    user, secret = make_admin()
    client = sign_in(user, secret)
    started(client, 3500)
    TotpDevice.objects.update(last_used_step=None)

    data = {"email": user.email, "password": PASSWORD, "totp": code(secret)}
    assert client.post("/login", data, secure=True).status_code == 302

    assert lifetime(client) > 1700


def test_health_check_does_not_extend_staff_session():
    client = sign_in(*make_admin())
    Session.objects.update(expire_date=timezone.now() + timedelta(seconds=60))

    client.get("/health/ready", secure=True)

    assert lifetime(client) <= 60


# R3
@pytest.mark.parametrize("name", ["Ivan\x1b[8m", "Ivan\nfake", "Ivan\u202efake", "Ivan\u2028fake"])
def test_name_with_control_characters_is_rejected(name):
    with pytest.raises(ValidationError):
        commands.register(guest(), email(), PASSWORD, name)


def test_ordinary_names_are_accepted():
    commands.register(guest(), email(), PASSWORD, "Анна-Мария О'Нил, мл. (2)")


def test_bootstrap_prompt_escapes_stored_name(monkeypatch):
    user = make_user()
    User.objects.filter(pk=user.pk).update(full_name="Ivan\x1b[8m")
    monkeypatch.setattr("builtins.input", lambda text="": "n")
    out = StringIO()

    with pytest.raises(CommandError, match="aborted"):
        call_command("bootstrap_admin", user.email, stdout=out)

    assert "\x1b" not in out.getvalue() and "x1b" in out.getvalue()


def test_bootstrap_command_stops_when_user_is_unknown(monkeypatch):
    calls = []
    monkeypatch.setattr(commands, "bootstrap_admin", lambda *args: calls.append(args))

    with pytest.raises(CommandError, match="not_found"):
        call_command("bootstrap_admin", email(), stdout=StringIO())

    assert calls == []


# R4
def test_limited_email_does_not_spend_the_address_limit(settings):
    settings.LOGIN_FAILURE_LIMIT = 2
    settings.LOGIN_ADDR_LIMIT = 5
    neighbour = make_user()
    stubborn = email()
    for _ in range(2):
        fail_login(ADDR, stubborn)
    for _ in range(10):
        with pytest.raises(RateLimited):
            commands.authenticate(guest(ADDR), stubborn, "ne-tot-parol-1", "")

    commands.authenticate(guest(ADDR), neighbour.email, PASSWORD, "")


# S2
@pytest.mark.parametrize("authenticated_at", [None, 0])
def test_staff_request_past_the_limit_is_not_served(authenticated_at):
    user, secret = make_admin()
    client = sign_in(user, secret)
    session = client.session
    if authenticated_at is None:
        del session["authenticated_at"]
    else:
        session["authenticated_at"] = authenticated_at
    session.save()

    res = client.get("/login", secure=True)

    assert user.email not in res.content.decode()
    assert "_auth_user_id" not in client.session


def test_student_session_ignores_the_staff_limit():
    user = make_user()
    client = sign_in(user)
    started(client, 10**7)

    res = client.get("/login", secure=True)

    assert user.email in res.content.decode()


# S3
@pytest.mark.parametrize("name", ["علی\u200cرضا", "क\u094d\u200dष"])
def test_names_with_joiners_are_accepted(name):
    address = email()

    commands.register(guest(), address, PASSWORD, name)

    assert User.objects.get(email=address).full_name == name


def test_soft_hyphen_is_removed_from_name():
    address = email()

    commands.register(guest(), address, PASSWORD, "Анна\u00adМария")

    assert User.objects.get(email=address).full_name == "АннаМария"


@pytest.mark.parametrize(
    "name",
    ["\u3164", "\u2800", "\u034f", "\u200d", "123", "Ivan\u3164", "Ivan\ue000", "Ivan\U000e0fff", "Ivan\u2029fake"],
)
def test_invisible_or_letterless_name_is_rejected(name):
    with pytest.raises(ValidationError):
        commands.register(guest(), email(), PASSWORD, name)


# S4
def test_bootstrap_prompt_escapes_stored_email(monkeypatch):
    user = make_user()
    hostile = '"a\x1b[8m"@example.test'
    User.objects.filter(pk=user.pk).update(email=hostile)
    monkeypatch.setattr("builtins.input", lambda text="": "n")
    out = StringIO()

    with pytest.raises(CommandError, match="aborted"):
        call_command("bootstrap_admin", hostile, stdout=out)

    assert "\x1b" not in out.getvalue() and "x1b" in out.getvalue()
