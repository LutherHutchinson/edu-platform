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


@pytest.mark.parametrize("name", ["DJANGO_SECRET_KEY", "POSTGRES_PASSWORD"])
@pytest.mark.parametrize("value", [None, ""])
def test_missing_secret_stops_startup(name, value):
    res = run("manage.py", "check", env={name: value})

    assert res.returncode != 0
    assert f"environment variable {name} is not set" in res.stderr


@pytest.mark.django_db
def test_ready(client):
    res = client.get("/health/ready")

    assert (res.status_code, res.json()) == (200, {"status": "ok"})


def closed_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_ready_without_database():
    port = str(closed_port())
    env = {"DJANGO_SETTINGS_MODULE": "config.settings", "POSTGRES_PORT": port, "POSTGRES_PASSWORD": "pw-marker-7f3a"}

    res = run("-c", SNIPPET, env=env)

    assert res.returncode == 0, res.stderr
    status, body = json.loads(res.stdout)
    assert (status, json.loads(body)) == (503, {"status": "unavailable"})
    assert "readiness: database unavailable" in res.stderr
    for detail in (port, "127.0.0.1", "pw-marker-7f3a"):
        assert detail not in res.stderr
