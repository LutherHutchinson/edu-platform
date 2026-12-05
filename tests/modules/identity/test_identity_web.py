import logging
from io import StringIO

import pytest
from django.core.management import CommandError, call_command
from django.db import connection
from django.test import Client
from support import PASSWORD, code, email

from modules.identity import queries
from modules.identity.exceptions import Unauthenticated
from modules.identity.models import TotpDevice, User

pytestmark = pytest.mark.django_db


@pytest.fixture
def as_app():
    """Права как у работающего приложения: забытый GRANT проявится только так."""
    with connection.cursor() as cur:
        cur.execute("SET LOCAL ROLE edu_app")
    yield
    with connection.cursor() as cur:
        cur.execute("RESET ROLE")


def web(**kwargs):
    return Client(HTTP_HOST="localhost", **kwargs)


def sign_up(client, address, **extra):
    return client.post("/register", {"email": address, "password": PASSWORD, "full_name": "Имя", **extra}, secure=True)


def sign_in(client, address, totp="", password=PASSWORD):
    return client.post("/login", {"email": address, "password": password, "totp": totp}, secure=True)


# AC-001-06
def test_registration_ignores_role_fields(as_app):
    address = email()

    res = sign_up(web(), address, role="admin", roles="admin", is_staff_account="1", status="blocked")

    assert res.status_code == 200
    user = User.objects.get(email=address)
    assert (user.is_staff_account, user.status, user.roles.count()) == (False, "active", 0)


# AC-001-07
def test_registration_page_hides_taken_email(as_app):
    address = email()
    first = sign_up(web(), address)
    second = sign_up(web(), address)

    def visible(res):
        return res.status_code, res.content.decode().split("csrfmiddlewaretoken")[0]

    assert first.status_code == 200
    assert visible(first) == visible(second)


def test_staff_journey_under_app_role(as_app):
    address, client = email(), web()
    sign_up(client, address)
    call_command("bootstrap_admin", address, "--yes", stdout=StringIO())
    with pytest.raises(CommandError, match="conflict"):
        call_command("bootstrap_admin", address, "--yes", stdout=StringIO())

    res = client.post("/totp", {"email": address, "password": PASSWORD}, secure=True)
    assert res.status_code == 200
    secret = res.context["enrollment"].secret
    assert "no-store" in res["Cache-Control"]
    res = client.post("/totp/confirm", {"email": address, "password": PASSWORD, "totp": code(secret)}, secure=True)
    assert res.status_code == 200

    anonymous = client.session.session_key
    TotpDevice.objects.update(last_used_step=None)
    res = sign_in(client, address, code(secret))

    assert (res.status_code, res["Location"]) == (302, "/login")
    assert client.session.session_key != anonymous
    assert client.cookies["sessionid"]["httponly"] and client.cookies["sessionid"]["secure"]
    actor = queries.get_actor(client.session)
    assert actor.mfa_passed and actor.has_role("admin")
    assert address in client.get("/login", secure=True).content.decode()

    assert client.post("/logout", secure=True).status_code == 302
    with pytest.raises(Unauthenticated):
        queries.get_actor(client.session)


@pytest.mark.parametrize("change", [{"session_epoch": 2}, {"status": "blocked"}])
def test_old_web_session_is_anonymous(change):
    address, client = email(), web()
    sign_up(client, address)
    sign_in(client, address)

    User.objects.filter(email=address).update(**change)

    with pytest.raises(Unauthenticated):
        queries.get_actor(client.session)
    page = client.get("/login", secure=True)
    assert page.status_code == 200 and address not in page.content.decode()


@pytest.mark.parametrize(
    ("path", "data", "status"),
    [
        ("/register", {"email": "bad", "password": PASSWORD, "full_name": "Имя"}, 422),
        ("/register", {}, 422),
        ("/login", {"email": "nobody@example.test", "password": PASSWORD}, 401),
        ("/totp", {"email": "nobody@example.test", "password": PASSWORD}, 401),
    ],
)
def test_errors_have_contract_status(path, data, status):
    res = web().post(path, data, secure=True)

    assert res.status_code == status
    assert PASSWORD not in res.content.decode()


# AC-001-11
def test_limited_login_page(settings, caplog, as_app):
    settings.LOGIN_FAILURE_LIMIT = 1
    caplog.set_level(logging.DEBUG)
    address, client = email(), web()
    sign_up(client, address)
    sign_in(client, address, "123123", password="ne-tot-parol-1")

    res = sign_in(client, address, "321321")

    assert res.status_code == 429
    for hidden in (PASSWORD, "ne-tot-parol-1", "123123", "321321"):
        assert hidden not in caplog.text


# F-IAM-10
@pytest.mark.parametrize("path", ["/register", "/login", "/logout", "/totp", "/totp/confirm"])
def test_post_without_csrf_token_is_rejected(path):
    res = web(enforce_csrf_checks=True).post(path, {"email": email(), "password": PASSWORD}, secure=True)

    assert res.status_code == 403
    assert not User.objects.exists()


def test_post_with_csrf_token_is_accepted():
    client = web(enforce_csrf_checks=True)
    client.get("/register", secure=True)
    token = client.cookies["csrftoken"].value

    res = client.post(
        "/register",
        {"email": email(), "password": PASSWORD, "full_name": "Имя", "csrfmiddlewaretoken": token},
        secure=True,
        HTTP_REFERER="https://localhost/register",
    )

    assert res.status_code == 200


def test_logout_requires_post():
    assert web().get("/logout", secure=True).status_code == 405
