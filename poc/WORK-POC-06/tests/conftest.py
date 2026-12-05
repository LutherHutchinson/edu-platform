import secrets
import threading
import time
import uuid
from dataclasses import dataclass

import cluster
import ledger
import pytest
import runner
import snapshot
import submit


@dataclass
class Work:
    env: cluster.Env
    attempt: uuid.UUID

    @property
    def name(self):
        return self.env.db


@pytest.fixture(scope="session")
def pg():
    c = cluster.Cluster()
    c.bootstrap()
    ledger.setup()
    return c


@pytest.fixture(autouse=True)
def records_unchanged(pg):
    """Оценки и ранее принятые отправки не меняются, что бы ни сломалось в тесте."""
    queries = [
        "SELECT id, score, xmin::text FROM grade",
        "SELECT attempt, snapshot, generation, xmin::text FROM submission",
        "SELECT attempt, kind, ref, xmin::text FROM artifact",
    ]
    before = [set(ledger.rows(q)) for q in queries]
    yield
    grades, *accepted = [set(ledger.rows(q)) for q in queries]
    assert grades == before[0]
    assert all(old <= new for old, new in zip(before[1:], accepted, strict=True))
    lost = "SELECT snapshot FROM submission WHERE snapshot NOT IN (SELECT unnest(%s::text[]))"
    with cluster.admin() as conn:
        names = [row[0] for row in conn.execute("SELECT datname FROM pg_database")]
    assert ledger.rows(lost, names) == []


@pytest.fixture
def work(pg):
    env = pg.create_env()
    ledger.register(env)
    return Work(env, ledger.new_attempt(env.db))


@pytest.fixture
def send(pg):
    def make(work, key="k1"):
        op = submit.accept(pg, work.attempt, key)
        return submit.run(pg, op)

    return make


@pytest.fixture
def make_runner():
    created = []
    key = secrets.token_bytes(32)

    def make(env, path, **kw):
        r = runner.Runner(key, path, **kw)
        r.register(env)
        created.append(r)

        def execute(sql, **opts):
            req = runner.Request(str(uuid.uuid4()), env.db, env.generation, sql, **opts)
            claims = {
                "audience": runner.AUDIENCE,
                "execution_id": req.execution_id,
                "db_name": req.db,
                "generation": req.generation,
                "expires_at": int(time.time()) + 60,
            }
            return r.execute(req, runner.sign(claims, key))

        return execute

    yield make
    for r in created:
        r.close()


@pytest.fixture
def copy_of(pg):
    return lambda work: submit.check_copy(pg, work.attempt)


@pytest.fixture
def deliver(pg):
    return lambda op: submit.run(pg, op)


@pytest.fixture
def archive(pg):
    return lambda work: submit.archive(pg, work.name)


@pytest.fixture
def reopen(pg):
    return lambda work, snap: submit.reopen(pg, work.name, snap)


@pytest.fixture
def reset(pg):
    return lambda work, generation: submit.reset(pg, work.name, generation)


def student(env, **kw):
    return cluster.connect(env.db, env.role, env.password, **kw)


def run_sql(env, *statements):
    with student(env) as conn:
        for statement in statements:
            cur = conn.execute(statement)
        return cur.fetchall() if cur.description else None


def make_log(env):
    run_sql(env, "CREATE TABLE agro.log (n int)")


def actual_name(db):
    """Пока среда заморожена, база живёт под другим именем."""
    frozen = db + snapshot.FROZEN_SUFFIX
    return frozen if db_exists(frozen) else db


def log_count(db):
    with cluster.admin(actual_name(db)) as conn:
        return conn.execute("SELECT count(*) FROM agro.log").fetchone()[0]


def wait_active(db, marker, timeout=5):
    query = "SELECT 1 FROM pg_stat_activity WHERE datname = %s AND state = 'active' AND query LIKE %s"
    deadline = time.monotonic() + timeout
    with cluster.admin() as conn:
        while time.monotonic() < deadline:
            if conn.execute(query, [db, f"%{marker}%"]).fetchone():
                return
            time.sleep(0.05)
    raise AssertionError(f"query did not start: {marker}")


def db_exists(db):
    with cluster.admin() as conn:
        return cluster._db_exists(conn, db)


class Background(threading.Thread):
    """Поток, который отдаёт результат или исключение вызывающему тесту."""

    def __init__(self, fn):
        super().__init__(daemon=True)
        self._fn = fn
        self.result = self.error = None
        self.start()

    def run(self):
        try:
            self.result = self._fn()
        except Exception as err:
            self.error = err

    def wait(self, timeout=30):
        self.join(timeout)
        assert not self.is_alive(), "background call did not finish"
        return self


def spy(monkeypatch, name, before=None, after=None):
    """Подменяет функцию snapshot и запоминает, что до точки инъекции дошли."""
    original = getattr(snapshot, name)
    calls = []

    def wrapped(*args):
        calls.append(args)
        if before:
            before(*args)
        result = original(*args)
        if after:
            after(*args)
        return result

    monkeypatch.setattr(snapshot, name, wrapped)
    return calls


def assert_clean_failure(work):
    assert ledger.submissions(work.attempt) == []
    assert ledger.rows("SELECT status FROM attempt WHERE id = %s", work.attempt) == [("in_progress",)]
    assert run_sql(work.env, "SELECT 1") == [(1,)]


def leftovers():
    """Базы и роли сред и снимков: неудачная операция не должна добавлять новых."""
    query = (
        "SELECT 'db', datname FROM pg_database WHERE datname ~ '^(env|snap)_'"
        " UNION SELECT 'role', rolname FROM pg_roles WHERE rolname ~ '^(env|snap)_'"
    )
    with cluster.admin() as conn:
        return set(conn.execute(query).fetchall())


def privileges(env):
    query = (
        "SELECT rolsuper, rolcreatedb, rolcreaterole, has_database_privilege(oid, %s, 'CREATE'),"
        " (SELECT count(*) FROM pg_auth_members m WHERE m.member = r.oid) FROM pg_roles r WHERE rolname = %s"
    )
    with cluster.admin() as conn:
        return conn.execute(query, [env.db, env.role]).fetchone()


def role_row(name):
    query = "SELECT rolcanlogin, rolconnlimit, rolconfig FROM pg_roles WHERE rolname = %s"
    with cluster.admin() as conn:
        return conn.execute(query, [name]).fetchone()


def owners(db):
    query = (
        "SELECT DISTINCT pg_get_userbyid(relowner) FROM pg_class c JOIN pg_namespace n ON n.oid = relnamespace"
        " WHERE nspname = 'agro'"
    )
    with cluster.admin(db) as conn:
        return {row[0] for row in conn.execute(query)}


def fingerprint(db):
    """Логическое состояние базы: файлы дампов побайтно различаются, сравнивать их нельзя."""
    schema = [
        "SELECT table_schema, table_name, column_name, data_type, column_default FROM information_schema.columns"
        " WHERE table_schema NOT IN ('pg_catalog', 'information_schema') ORDER BY 1, 2, 3",
        "SELECT conname, pg_get_constraintdef(c.oid) FROM pg_constraint c JOIN pg_namespace n ON n.oid = connamespace"
        " WHERE nspname = 'agro' ORDER BY 1, 2",
        "SELECT indexdef FROM pg_indexes WHERE schemaname = 'agro' ORDER BY 1",
        "SELECT pg_get_functiondef(p.oid) FROM pg_proc p JOIN pg_namespace n ON n.oid = pronamespace"
        " WHERE nspname = 'agro' ORDER BY 1",
        "SELECT viewname, definition FROM pg_views WHERE schemaname = 'agro' ORDER BY 1",
        "SELECT sequencename, last_value FROM pg_sequences WHERE schemaname = 'agro' ORDER BY 1",
        "SELECT loid, pageno, encode(data, 'hex') FROM pg_largeobject ORDER BY 1, 2",
    ]
    # имя роли среды совпадает с именем базы и различается у копии
    rights = [
        "SELECT nspname, ARRAY(SELECT replace(a::text, current_database(), 'self')"
        " FROM unnest(coalesce(nspacl, acldefault('n', nspowner))) a ORDER BY 1)"
        " FROM pg_namespace WHERE nspname = 'agro'",
        "SELECT relname, relpersistence, ARRAY(SELECT replace(a::text, current_database(), 'self')"
        " FROM unnest(coalesce(relacl, acldefault(CASE relkind WHEN 'S' THEN 's' ELSE 'r' END::\"char\", relowner))) a"
        " ORDER BY 1) FROM pg_class WHERE relnamespace = 'agro'::regnamespace ORDER BY 1",
        "SELECT tablename, policyname, permissive, cmd, qual, with_check,"
        " ARRAY(SELECT replace(r::text, current_database(), 'self') FROM unnest(roles) r ORDER BY 1)"
        " FROM pg_policies ORDER BY 1, 2",
        "SELECT defaclnamespace::regnamespace::text, defaclobjtype::text,"
        " ARRAY(SELECT replace(a::text, current_database(), 'self') FROM unnest(defaclacl) a ORDER BY 1)"
        " FROM pg_default_acl ORDER BY 1, 2",
    ]
    tables = (
        "SELECT format('%I.%I', schemaname, tablename) FROM pg_tables WHERE schemaname = 'agro'"
        " UNION SELECT format('%I.%I', schemaname, matviewname) FROM pg_matviews WHERE schemaname = 'agro' ORDER BY 1"
    )
    with cluster.admin(db) as conn:
        state = [conn.execute(query).fetchall() for query in [*schema, *rights]]
        for (table,) in conn.execute(tables).fetchall():
            digest = f"SELECT count(*), md5(string_agg(t::text, ',' ORDER BY t::text)) FROM {table} t"
            state.append((table, conn.execute(digest).fetchone()))
    return state
