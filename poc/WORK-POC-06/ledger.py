import secrets
import uuid

import cluster

ENGINE_VERSION = "18.6"
_PASSWORD = secrets.token_hex(16)

SCHEMA = """
DROP TABLE IF EXISTS environment, attempt, operation, submission, artifact, grade, outbox;
CREATE TABLE environment (name text PRIMARY KEY, db text NOT NULL, generation int NOT NULL, frozen_by uuid);
CREATE TABLE attempt (id uuid PRIMARY KEY, environment text NOT NULL, status text NOT NULL);
CREATE TABLE operation (
    id uuid PRIMARY KEY, attempt uuid NOT NULL, key text NOT NULL, generation int NOT NULL,
    engine_version text NOT NULL, status text NOT NULL, worker uuid, manifest text, UNIQUE (attempt, key));
CREATE TABLE submission (
    attempt uuid PRIMARY KEY, key text NOT NULL, operation uuid NOT NULL UNIQUE, generation int NOT NULL,
    engine_version text NOT NULL, manifest text NOT NULL, UNIQUE (attempt, key));
CREATE TABLE artifact (attempt uuid NOT NULL, kind text NOT NULL, sha256 text NOT NULL, UNIQUE (attempt, kind));
CREATE TABLE grade (id int PRIMARY KEY, score numeric(5,2) NOT NULL);
CREATE TABLE outbox (id serial PRIMARY KEY, kind text NOT NULL, attempt uuid NOT NULL);
INSERT INTO grade VALUES (1, 87.50), (2, 40.00);
GRANT SELECT ON environment, attempt, operation, submission, artifact, grade, outbox TO platform_app;
GRANT INSERT ON environment, attempt, operation, submission, artifact, outbox TO platform_app;
GRANT UPDATE ON environment, attempt, operation TO platform_app;
GRANT USAGE ON SEQUENCE outbox_id_seq TO platform_app;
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
    return rows("SELECT operation, generation, manifest FROM submission WHERE attempt = %s", attempt)
