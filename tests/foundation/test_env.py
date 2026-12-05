import json
import socket

import pytest
from helpers import run

SNIPPET = """
import json, django
django.setup()
from django.test import Client
res = Client().get("/health/ready", HTTP_HOST="localhost")
print(json.dumps([res.status_code, res.content.decode()]))
"""


@pytest.mark.parametrize(
    ("role", "name"),
    [
        ("app", "DJANGO_SECRET_KEY"),
        ("app", "POSTGRES_APP_PASSWORD"),
        ("app", "TOTP_ENCRYPTION_KEY"),
        ("owner", "POSTGRES_PASSWORD"),
    ],
)
@pytest.mark.parametrize("value", [None, ""])
def test_missing_secret_stops_startup(role, name, value):
    res = run("manage.py", "check", env={"DJANGO_DB_ROLE": role, name: value})

    assert res.returncode != 0
    assert f"environment variable {name} is not set" in res.stderr


@pytest.mark.django_db
def test_ready(client):
    res = client.get("/health/ready")

    assert (res.status_code, res.json()) == (200, {"status": "ok"})


def test_app_does_not_need_owner_password():
    res = run("manage.py", "check", env={"POSTGRES_PASSWORD": None})

    assert res.returncode == 0, res.stderr


def test_unknown_db_role_stops_startup():
    res = run("manage.py", "check", env={"DJANGO_DB_ROLE": "root"})

    assert res.returncode != 0
    assert "DJANGO_DB_ROLE must be app or owner" in res.stderr


def closed_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_ready_without_database():
    port = str(closed_port())
    env = {"POSTGRES_PORT": port, "POSTGRES_APP_PASSWORD": "pw-marker-7f3a"}

    res = run("-c", SNIPPET, env=env)

    assert res.returncode == 0, res.stderr
    status, body = json.loads(res.stdout)
    assert (status, json.loads(body)) == (503, {"status": "unavailable"})
    assert "readiness: database unavailable" in res.stderr
    for detail in (port, "127.0.0.1", "pw-marker-7f3a"):
        assert detail not in res.stderr
