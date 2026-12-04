import secrets
import time
import uuid

import cluster
import pytest
import runner


@pytest.fixture(scope="session")
def pg():
    c = cluster.Cluster()
    c.bootstrap()
    return c


@pytest.fixture(scope="session")
def a(pg):
    return pg.create_env()


@pytest.fixture(scope="session")
def b(pg):
    return pg.create_env()


@pytest.fixture
def env(pg):
    """Отдельная среда для тестов, которые меняют роль или сбрасывают базу."""
    return pg.create_env()


@pytest.fixture
def key():
    return secrets.token_bytes(32)


@pytest.fixture
def registry(tmp_path):
    return tmp_path / "runs.db"


@pytest.fixture
def make_runner(key, registry):
    created = []

    def make(env, **kw):
        r = runner.Runner(key, registry, **kw)
        r.register(env)
        created.append(r)
        return r

    yield make
    for r in created:
        r.close()


@pytest.fixture
def svc(make_runner, env):
    return make_runner(env)


@pytest.fixture
def make_request():
    def make(env, sql, **kw):
        kw.setdefault("execution_id", str(uuid.uuid4()))
        return runner.Request(db=env.db, generation=env.generation, sql=sql, **kw)

    return make


@pytest.fixture
def make_token(key):
    def make(req, sign_key=None, **override):
        claims = {
            "audience": runner.AUDIENCE,
            "execution_id": req.execution_id,
            "db_name": req.db,
            "generation": req.generation,
            "expires_at": int(time.time()) + 60,
        }
        return runner.sign(claims | override, sign_key or key)

    return make


def student(env, **kw):
    return cluster.connect(env.db, env.role, env.password, **kw)


def wait_active(env, marker, timeout=5):
    """Ждёт, пока запрос с меткой начнёт исполняться."""
    query = "SELECT pid FROM pg_stat_activity WHERE datname = %s AND state = 'active' AND query LIKE %s"
    deadline = time.monotonic() + timeout
    with cluster.admin() as conn:
        while time.monotonic() < deadline:
            row = conn.execute(query, [env.db, f"%{marker}%"]).fetchone()
            if row:
                return row[0]
            time.sleep(0.05)
    raise AssertionError(f"query did not start: {marker}")


def make_counter(env):
    with student(env) as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS agro.counter (n int)")
        conn.execute("DELETE FROM agro.counter")
        conn.execute("INSERT INTO agro.counter VALUES (0)")


def counter(env):
    with student(env) as conn:
        return conn.execute("SELECT n FROM agro.counter").fetchone()[0]


def running(env, marker):
    """Жив ли backend с меткой, проверка мимо runner."""
    query = "SELECT 1 FROM pg_stat_activity WHERE datname = %s AND state = 'active' AND query LIKE %s"
    with cluster.admin() as conn:
        return conn.execute(query, [env.db, f"%{marker}%"]).fetchone() is not None


def wait_gone(env, marker, timeout=15):
    deadline = time.monotonic() + timeout
    while running(env, marker):
        assert time.monotonic() < deadline, f"query is still running: {marker}"
        time.sleep(0.1)
