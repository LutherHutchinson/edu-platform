"""Снимок как копия базы средствами PostgreSQL: что сохраняется, выполняется ли код, кто чем владеет."""

import secrets
import sys
import time
import uuid
from pathlib import Path

import cluster
import ledger
import psycopg
import snapshot
from psycopg import sql

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
from conftest import fingerprint  # noqa: E402

HOLDER = "snapshot_owner"
LARGE_ROWS = 1_000_000
REPEATS = 5


def prepare(pg):
    with pg.provisioner() as conn:
        cluster._ensure_role(conn, HOLDER, secrets.token_hex(16), "")
        conn.execute(f"ALTER ROLE {HOLDER} NOLOGIN")
        conn.execute(f"GRANT {HOLDER} TO provisioner WITH INHERIT TRUE, SET TRUE")


def query(db, text, *params):
    with cluster.admin(db) as conn:
        cur = conn.execute(text, params or None)
        return cur.fetchall() if cur.description else None


def copy(pg, source, target):
    with pg.provisioner() as conn:
        stmt = sql.SQL("CREATE DATABASE {} TEMPLATE {} ALLOW_CONNECTIONS false")
        conn.execute(stmt.format(sql.Identifier(target), sql.Identifier(source)))
        cluster._revoke_public(conn, target)


def allow(pg, db, value):
    with pg.provisioner() as conn:
        stmt = sql.SQL("ALTER DATABASE {} ALLOW_CONNECTIONS {}")
        conn.execute(stmt.format(sql.Identifier(db), sql.SQL("true" if value else "false")))


def reassign(pg, db, old, new):
    allow(pg, db, True)
    ident, was, to = sql.Identifier(db), sql.Identifier(old), sql.Identifier(new)
    schemas = (
        "SELECT nspname FROM pg_namespace WHERE nspname NOT LIKE 'pg\\_%%' AND nspname <> 'information_schema'"
        " AND pg_get_userbyid(nspowner) = %s"
    )
    with pg.provisioner(db) as conn:
        # без CREATE на базе и схемах новый владелец не может принять объекты
        conn.execute(sql.SQL("GRANT CREATE ON DATABASE {} TO {}").format(ident, to))
        for (schema,) in conn.execute(schemas, [old]).fetchall():
            conn.execute(sql.SQL("GRANT CREATE ON SCHEMA {} TO {}").format(sql.Identifier(schema), to))
        conn.execute(sql.SQL("REASSIGN OWNED BY {} TO {}").format(was, to))
        conn.execute(sql.SQL("DROP OWNED BY {}").format(was))
        conn.execute(sql.SQL("REVOKE CREATE ON DATABASE {} FROM {}").format(ident, to))


def take(pg, env):
    name = f"snap_{secrets.token_hex(8)}"
    token = uuid.uuid4()
    snapshot.freeze(pg, env.db, token)
    try:
        source = snapshot.current_name(pg, env.db)
        copy(pg, source, name)
        reassign(pg, name, env.role, HOLDER)
        # DROP OWNED отзывает права и на общих объектах, в том числе CONNECT на исходную базу
        with pg.provisioner() as conn:
            conn.execute(f"GRANT CONNECT, TEMPORARY ON DATABASE {source} TO {env.role}")
        allow(pg, name, False)
    finally:
        snapshot.unfreeze(pg, env.db, token)
    return name


def restore(pg, snap):
    name = f"env_{secrets.token_hex(8)}"
    env = cluster.Env(name, name, secrets.token_hex(16))
    with pg.provisioner() as conn:
        cluster._create_role(conn, env)
    copy(pg, snap, name)
    reassign(pg, name, HOLDER, name)
    with pg.provisioner() as conn:
        conn.execute(f"GRANT CONNECT, TEMPORARY ON DATABASE {name} TO {name}")
    return env


def student(env, *statements):
    with cluster.connect(env.db, env.role, env.password) as conn:
        for text in statements:
            cur = conn.execute(text)
        return cur.fetchall() if cur.description else None


def plant(env):
    student(
        env,
        # ловушка: падает при любой проверке строк вне исходной базы
        "CREATE FUNCTION agro.trap(v int) RETURNS boolean LANGUAGE plpgsql AS $$ BEGIN"
        f" IF current_database() <> '{env.db}' THEN RAISE EXCEPTION 'student code ran'; END IF; RETURN true; END $$",
        "CREATE TABLE agro.trapped (v int CHECK (agro.trap(v)))",
        "INSERT INTO agro.trapped VALUES (1)",
        "CREATE TABLE agro.expiring (until timestamptz CHECK (until > now()))",
        "INSERT INTO agro.expiring VALUES (now() + interval '1 second')",
        "CREATE TABLE agro.src (n int)",
        "CREATE MATERIALIZED VIEW agro.stale AS SELECT count(*) AS n FROM agro.src",
        "INSERT INTO agro.src VALUES (1)",
        "CREATE SEQUENCE agro.seq",
        "SELECT nextval('agro.seq')",
        "SELECT lo_from_bytea(0, 'blob'::bytea)",
        "GRANT SELECT ON agro.field TO PUBLIC",
        "ALTER DEFAULT PRIVILEGES IN SCHEMA agro GRANT SELECT ON TABLES TO PUBLIC",
        "CREATE FUNCTION agro.who() RETURNS name LANGUAGE sql SECURITY DEFINER AS 'SELECT current_user'",
        "ALTER TABLE agro.sensor ENABLE ROW LEVEL SECURITY",
        "ALTER TABLE agro.sensor FORCE ROW LEVEL SECURITY",
        "REVOKE SELECT ON agro.reading FROM CURRENT_USER",
    )
    time.sleep(1.5)


def refused(call):
    try:
        call()
    except psycopg.Error as err:
        return type(err).__name__
    return "NOT refused"


def behaviour(pg):
    env = pg.create_env()
    ledger.register(env)
    plant(env)
    before = fingerprint(env.db)
    snap = take(pg, env)
    print("snapshot taken, student code did not abort it")
    print("source still usable:", student(env, "SELECT count(*) FROM agro.trapped"))
    pg.drop_env(env)
    print("source environment and role dropped")
    new = restore(pg, snap)
    after = fingerprint(new.db)
    print("fingerprint equal (data, constraints, matview, sequences, large objects):", before == after)
    print("stale matview kept:", student(new, "SELECT n FROM agro.stale"))
    print("expired CHECK row kept:", student(new, "SELECT count(*) FROM agro.expiring"))
    print("security definer runs as new role:", student(new, "SELECT agro.who()") == [(new.role,)])
    print("revoked self SELECT kept:", refused(lambda: student(new, "SELECT 1 FROM agro.reading LIMIT 1")))
    owners = query(
        new.db, "SELECT DISTINCT pg_get_userbyid(relowner) FROM pg_class WHERE relnamespace = 'agro'::regnamespace"
    )
    print("relation owners are the new role:", owners == [(new.role,)])
    print(
        "new role attributes:",
        query("postgres", "SELECT rolsuper, rolcreatedb, rolcreaterole FROM pg_roles WHERE rolname = %s", new.role),
    )
    student(new, "DELETE FROM agro.src")
    second = restore(pg, snap)
    print("snapshot unaffected by writes in a copy:", student(second, "SELECT count(*) FROM agro.src"))
    print("student login to snapshot:", refused(lambda: cluster.connect(snap, new.role, new.password).close()))
    print("superuser login to snapshot:", refused(lambda: query(snap, "SELECT 1")))


def timings(pg, rows):
    env = pg.create_env()
    ledger.register(env)
    if rows:
        student(env, f"INSERT INTO agro.reading SELECT 1, now(), 1 FROM generate_series(1, {rows - 10000})")
    label = "large" if rows else "small"
    spent = {"take": [], "restore": []}
    for _ in range(REPEATS):
        started = time.perf_counter()
        snap = take(pg, env)
        spent["take"].append(time.perf_counter() - started)
        started = time.perf_counter()
        copied = restore(pg, snap)
        spent["restore"].append(time.perf_counter() - started)
        size = query("postgres", "SELECT pg_database_size(%s)", snap)[0][0]
        pg.drop_env(copied)
        with pg.provisioner() as conn:
            conn.execute(f"DROP DATABASE {snap}")
    for name, values in spent.items():
        values = sorted(v * 1000 for v in values)
        print(f"{label} {name}: median {values[len(values) // 2]:.0f} ms, max {values[-1]:.0f} ms, n={len(values)}")
    print(f"{label} snapshot size: {size} bytes")
    pg.drop_env(env)


def main():
    pg = cluster.Cluster()
    pg.bootstrap()
    ledger.setup()
    prepare(pg)
    behaviour(pg)
    timings(pg, 0)
    timings(pg, LARGE_ROWS)


if __name__ == "__main__":
    main()
