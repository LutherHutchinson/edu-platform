import cluster
import ledger
import psycopg
import pytest
import submit
from conftest import Background, Work, fingerprint, run_sql, spy, student

RICH = [
    "CREATE TABLE agro.note (id serial PRIMARY KEY, body text)",
    "INSERT INTO agro.note (body) VALUES ('a'), ('b')",
    "CREATE VIEW agro.big AS SELECT * FROM agro.field WHERE area > 100",
    "CREATE MATERIALIZED VIEW agro.total AS SELECT count(*) AS n FROM agro.reading",
    "SELECT lo_from_bytea(0, 'blob'::bytea)",
    "GRANT SELECT ON agro.note TO PUBLIC",
]


def test_p01_submission_restores_same_state(pg, store, send, work):
    run_sql(work.env, *RICH)
    before = fingerprint(work.env.db)
    assert send(work) == "succeeded"
    [(_, generation, manifest)] = ledger.submissions(work.attempt)
    assert generation == 1
    assert store.read(manifest)["status"] == "sealed"
    assert fingerprint(submit.check_copy(pg, store, work.attempt).db) == before


def test_p02_later_changes_do_not_reach_snapshot(pg, store, send, work):
    before = fingerprint(work.env.db)
    assert send(work) == "succeeded"
    run_sql(work.env, "DELETE FROM agro.reading", "CREATE TABLE agro.later (n int)")
    assert fingerprint(submit.check_copy(pg, store, work.attempt).db) == before


def test_p03_check_copy_is_new_database_and_role(pg, store, send, work):
    assert send(work) == "succeeded"
    copy = submit.check_copy(pg, store, work.attempt)
    assert copy.db != work.env.db
    run_sql(copy, "DELETE FROM agro.reading")
    assert run_sql(work.env, "SELECT count(*) FROM agro.reading") == [(10000,)]
    with pytest.raises(psycopg.OperationalError):
        student(cluster.Env(work.env.db, copy.role, copy.password)).close()


def test_p03_ac_006_16_reset_returns_last_submission(pg, store, send, work):
    run_sql(work.env, "CREATE TABLE agro.step (n int)", "INSERT INTO agro.step VALUES (1)")
    assert send(work) == "succeeded"
    run_sql(work.env, "UPDATE agro.step SET n = 2")
    assert send(Work(work.env, ledger.new_attempt(work.name))) == "succeeded"
    before = fingerprint(work.env.db)
    run_sql(work.env, "DROP TABLE agro.step")
    new = submit.reset(pg, store, work.name, 1)
    assert new.generation == 2
    assert fingerprint(new.db) == before
    assert run_sql(new, "SELECT n FROM agro.step") == [(2,)]


def test_p03_reset_without_submission_uses_template(pg, store, work):
    run_sql(work.env, "CREATE TABLE agro.step (n int)")
    new = submit.reset(pg, store, work.name, 1)
    assert run_sql(new, "SELECT to_regclass('agro.step'), count(*) FROM agro.reading") == [(None, 10000)]


def test_n07_open_transaction_blocks_accept(pg, work):
    with student(work.env, autocommit=False) as conn:
        conn.execute("CREATE TABLE agro.pending (n int)")
        with pytest.raises(submit.Conflict, match="session_open"):
            submit.accept(pg, work.attempt, "k1")
        conn.execute("INSERT INTO agro.pending VALUES (1)")
        conn.commit()
    assert run_sql(work.env, "SELECT n FROM agro.pending") == [(1,)]
    assert ledger.rows("SELECT status FROM attempt WHERE id = %s", work.attempt) == [("in_progress",)]


def test_c14_same_key_concurrently_gives_one_result(pg, store, work):
    calls = [Background(lambda: submit.accept(pg, work.attempt, "k1")) for _ in range(2)]
    first, second = (c.wait() for c in calls)
    assert first.error is None and second.error is None
    assert first.result == second.result
    runs = [Background(lambda: submit.run(pg, store, first.result)) for _ in range(2)]
    done = [r.wait(90) for r in runs]
    # второму worker можно ответить отказом, важен общий итог
    assert all(r.error is None or isinstance(r.error, submit.Conflict) for r in done)
    assert submit.run(pg, store, first.result) == "succeeded"
    assert len(ledger.submissions(work.attempt)) == 1
    run_sql(work.env, "SELECT 1")


def test_c14_redelivery_during_dump_keeps_environment_frozen(pg, store, work, monkeypatch):
    op = submit.accept(pg, work.attempt, "k1")
    nested, writes = [], []

    def redeliver(*args):
        if nested:
            return
        nested.append(None)
        nested[0] = Background(lambda: submit.run(pg, store, op))
        # ждать конца нельзя: реализация вправе поставить второго worker в очередь за первым
        nested[0].join(10)
        try:
            student(work.env).close()
            writes.append(True)
        except psycopg.OperationalError:
            writes.append(False)

    spy(monkeypatch, "dump", before=redeliver)
    assert submit.run(pg, store, op) == "succeeded"
    nested[0].wait(90)
    assert writes == [False]
    assert len(ledger.submissions(work.attempt)) == 1


def test_c14_different_keys_conflict(pg, work):
    calls = [Background(lambda k=k: submit.accept(pg, work.attempt, k)) for k in ("k1", "k2")]
    done = [c.wait() for c in calls]
    assert sorted(type(c.error).__name__ for c in done) == ["Conflict", "NoneType"]


@pytest.mark.parametrize(
    "query",
    [
        "UPDATE submission SET manifest = 'x'",
        "DELETE FROM submission",
        "UPDATE artifact SET sha256 = 'x'",
        "DELETE FROM artifact",
        "UPDATE grade SET score = 0",
        "DELETE FROM grade",
        "INSERT INTO grade VALUES (3, 0)",
        "TRUNCATE grade",
        "DROP TABLE grade",
        "DROP TABLE submission",
        "DROP TABLE artifact",
    ],
)
def test_n15_records_are_immutable(send, work, query):
    assert send(work) == "succeeded"
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        ledger.rows(query)


def test_n15_ac_012_09_sealed_object_survives_delete(store, send, work):
    assert send(work) == "succeeded"
    manifest = ledger.submissions(work.attempt)[0][2]
    sha = store.read(manifest)["entries"][submit.DUMP]
    with pytest.raises(Exception, match="sealed"):
        store.delete(sha)
    assert store.object(sha).exists()
    with pytest.raises(Exception, match="sealed"):
        store.add(manifest, "extra", store.object(sha))
