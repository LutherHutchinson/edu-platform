import json
import threading

import psycopg
import pytest
from django.conf import settings
from django.db import connection, connections
from helpers import run

SNIPPET = """
import json, django
django.setup()
from django.conf import settings
print(json.dumps(settings.DATABASES["default"]["OPTIONS"].get("pool")))
"""


def pool_options(value):
    res = run("-c", SNIPPET, env={"POSTGRES_POOL_MAX": value})
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


@pytest.mark.usefixtures("committed")
def test_more_threads_than_the_pool_never_open_more_connections():
    pool = settings.DATABASES["default"]["OPTIONS"].get("pool") or {}
    limit = pool.get("max_size", 20)
    threads = limit * 3
    start = threading.Barrier(threads)
    pids, errors = set(), []

    def request():
        try:
            start.wait()
            with connection.cursor() as cur:
                cur.execute("SELECT pg_backend_pid(), pg_sleep(0.05)")
                pids.add(cur.fetchone()[0])
        except Exception as err:
            errors.append(type(err).__name__)
        finally:
            connections.close_all()

    workers = [threading.Thread(target=request) for _ in range(threads)]
    for t in workers:
        t.start()
    for t in workers:
        t.join()

    assert not errors
    assert len(pids) <= limit


# соединение, оборванное пока лежало в пуле, не должно доставаться запросу
@pytest.mark.usefixtures("committed")
def test_a_dead_pooled_connection_is_replaced():
    connection.close()
    connection.close_pool()
    with connection.cursor() as cur:
        cur.execute("SELECT pg_backend_pid()")
        pid = cur.fetchone()[0]
    connection.close()
    with psycopg.connect(**connection.get_connection_params(), autocommit=True) as admin:
        admin.execute("SELECT pg_terminate_backend(%s, 5000)", [pid])

    with connection.cursor() as cur:
        cur.execute("SELECT pg_backend_pid()")
        assert cur.fetchone()[0] != pid


@pytest.mark.parametrize(("value", "size"), [(None, 20), ("", 20), ("7", 7)])
def test_pool_size_comes_from_the_environment(value, size):
    assert pool_options(value)["max_size"] == size


def test_zero_turns_the_pool_off():
    assert pool_options("0") is None


@pytest.mark.parametrize("value", ["-1", "many"])
def test_bad_pool_size_stops_startup(value):
    res = run("manage.py", "check", env={"POSTGRES_POOL_MAX": value})

    assert res.returncode != 0
    assert "POSTGRES_POOL_MAX must be a non-negative integer" in res.stderr
