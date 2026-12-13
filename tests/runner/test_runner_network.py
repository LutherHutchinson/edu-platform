"""Сетевые границы runner на настоящих контейнерах из deploy/compose.yaml."""

import json
import os
import socket
import subprocess
import urllib.error
import urllib.request

import pytest

PROJECT = os.environ.get("COMPOSE_PROJECT_NAME", "edu-platform")
# runner: (его прокси, его кластер); всё остальное для него чужое
RUNNERS = {"runner": ("runner-gate", "learning-db"), "check-runner": ("check-runner-gate", "check-db")}
PROBE = """
import json, socket, sys
def is_open(host, port):
    try:
        socket.create_connection((host, port), 2).close()
        return True
    except OSError:
        return False
print(json.dumps([[h, p] for h, p in json.loads(sys.argv[1]) if is_open(h, p)]))
"""


def docker(*args):
    res = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=60)
    assert res.returncode == 0, res.stderr
    return res.stdout


@pytest.fixture(scope="module")
def services():
    ids = docker("ps", "-q", "--filter", f"label=com.docker.compose.project={PROJECT}").split()
    assert ids, f"compose project {PROJECT} is not running"
    return {c["Config"]["Labels"]["com.docker.compose.service"]: c for c in json.loads(docker("inspect", *ids))}


def reachable(services, runner, targets):
    out = docker("exec", services[runner]["Id"], "python", "-c", PROBE, json.dumps(targets))
    return [tuple(t) for t in json.loads(out)]


def addresses(container):
    ips = [n["IPAddress"] for n in container["NetworkSettings"]["Networks"].values()]
    ports = [int(p.split("/")[0]) for p in container["Config"].get("ExposedPorts", {})]
    return [(ip, port) for ip in ips for port in ports]


def published(container):
    return [int(b[0]["HostPort"]) for b in container["NetworkSettings"]["Ports"].values() if b]


@pytest.mark.parametrize("runner", RUNNERS)
def test_runner_cannot_reach_foreign_services(services, runner):
    own = {runner, *RUNNERS[runner]}
    foreign = {name: c for name, c in services.items() if name not in own}
    assert {"db", "redis"} | (RUNNERS.keys() - {runner}) <= foreign.keys()
    targets = [t for c in foreign.values() for t in addresses(c)]
    # на Docker Desktop это имя ведёт на localhost хоста, то есть на все опубликованные порты
    targets += [("host.docker.internal", p) for c in foreign.values() for p in published(c)]

    assert reachable(services, runner, targets) == []


@pytest.mark.parametrize("runner", RUNNERS)
def test_runner_has_no_default_route(services, runner):
    routes = docker("exec", services[runner]["Id"], "cat", "/proc/net/route").splitlines()[1:]

    assert [r for r in routes if r.split()[1] == "00000000"] == []


@pytest.mark.parametrize("runner", RUNNERS)
def test_runner_reaches_its_cluster(services, runner):
    target = [(RUNNERS[runner][1], 5432)]

    assert reachable(services, runner, target) == target


@pytest.mark.parametrize("name", ["db", "redis", "learning-db", "check-db"])
def test_host_reaches_published_port(services, name):
    [port] = published(services[name])

    socket.create_connection(("127.0.0.1", port), 5).close()


@pytest.mark.parametrize("gate", [gate for gate, _ in RUNNERS.values()])
def test_host_gets_runner_response(services, gate):
    # один TCP-коннект ничего не доказывает: прокси примет его и при мёртвом runner
    [port] = published(services[gate])

    with pytest.raises(urllib.error.HTTPError) as err:
        urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5)
    assert err.value.code == 404
