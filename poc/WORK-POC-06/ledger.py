import contextlib
import secrets
import uuid

import cluster

ENGINE_VERSION = "18.6"
_PASSWORD = secrets.token_hex(16)

SCHEMA = """
DROP TABLE IF EXISTS environment, attempt, operation, submission, artifact, grade, outbox, db_copy;
CREATE TABLE db_copy (
    name text PRIMARY KEY, kind text NOT NULL, source text,
    creator uuid NOT NULL, ready boolean NOT NULL DEFAULT false);
CREATE OR REPLACE FUNCTION db_copy_keep_ready() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.ready AND NOT NEW.ready THEN
        RAISE EXCEPTION 'snapshot is immutable';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER keep_ready BEFORE UPDATE ON db_copy FOR EACH ROW EXECUTE FUNCTION db_copy_keep_ready();
CREATE TABLE environment (
    name text PRIMARY KEY, db text NOT NULL, generation int NOT NULL, frozen_by uuid, archive text REFERENCES db_copy);
CREATE TABLE attempt (id uuid PRIMARY KEY, environment text NOT NULL, status text NOT NULL);
CREATE TABLE operation (
    id uuid PRIMARY KEY, attempt uuid NOT NULL, key text NOT NULL, generation int NOT NULL,
    engine_version text NOT NULL, status text NOT NULL, worker uuid, snapshot text REFERENCES db_copy,
    tries int NOT NULL DEFAULT 0, UNIQUE (attempt, key));
CREATE TABLE submission (
    attempt uuid PRIMARY KEY, key text NOT NULL, operation uuid NOT NULL UNIQUE, generation int NOT NULL,
    engine_version text NOT NULL, snapshot text NOT NULL REFERENCES db_copy, UNIQUE (attempt, key));
CREATE TABLE artifact (
    attempt uuid NOT NULL, kind text NOT NULL, ref text NOT NULL REFERENCES db_copy, UNIQUE (attempt, kind));
CREATE TABLE grade (id int PRIMARY KEY, score numeric(5,2) NOT NULL);
CREATE TABLE outbox (id serial PRIMARY KEY, kind text NOT NULL, attempt uuid NOT NULL);
INSERT INTO grade VALUES (1, 87.50), (2, 40.00);
GRANT SELECT ON environment, attempt, operation, submission, artifact, grade, outbox TO platform_app;
GRANT INSERT ON environment, attempt, operation, submission, artifact, outbox TO platform_app;
GRANT UPDATE ON environment, attempt, operation TO platform_app;
GRANT USAGE ON SEQUENCE outbox_id_seq TO platform_app;
GRANT SELECT, INSERT, DELETE ON db_copy TO platform_app;
GRANT UPDATE (ready) ON db_copy TO platform_app;
"""


def setup():
    with cluster.admin(cluster.PLATFORM_DB) as conn:
        # владелец базы владеет и схемой public, а значит может удалить любую таблицу в ней
        conn.execute("ALTER DATABASE platform_db OWNER TO postgres")
        conn.execute("GRANT CONNECT ON DATABASE platform_db TO platform_app")
        conn.execute(SCHEMA)
        conn.execute(f"ALTER ROLE platform_app PASSWORD '{_PASSWORD}'")


def app(**kw):
    return cluster.connect(cluster.PLATFORM_DB, "platform_app", _PASSWORD, **kw)


def rows(query, *params):
    with app() as conn:
        cur = conn.execute(query, params)
        return cur.fetchall() if cur.description else []


@contextlib.contextmanager
def try_lock(token):
    """True, если блокировка токена взята; живёт вместе с соединением."""
    with app() as conn:
        yield conn.execute("SELECT pg_try_advisory_lock(hashtext(%s))", [str(token)]).fetchone()[0]


def register(env):
    rows("INSERT INTO environment (name, db, generation) VALUES (%s, %s, %s)", env.db, env.db, env.generation)


def new_attempt(name):
    attempt = uuid.uuid4()
    rows("INSERT INTO attempt VALUES (%s, %s, 'in_progress')", attempt, name)
    return attempt


def environment(name):
    """Текущая база и поколение среды."""
    return rows("SELECT db, generation FROM environment WHERE name = %s", name)[0]


def submissions(attempt):
    return rows("SELECT operation, generation, snapshot FROM submission WHERE attempt = %s", attempt)
