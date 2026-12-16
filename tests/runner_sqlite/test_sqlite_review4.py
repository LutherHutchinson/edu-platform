"""WORK-M1B-002, срез 4: находки независимого ревью по лимитам проверочных запусков SQLite."""

from sqlite_server_support import CEILINGS, Service, execute

from edu_runner.sqlite import executor as sqlite_executor

MB = 1024 * 1024


def test_a_check_run_without_max_db_bytes_cannot_exceed_the_runner_ceiling(tmp_path):
    svc = Service(tmp_path, ceilings={**CEILINGS, "max_db_bytes": 32 * 1024})
    try:
        svc.database()

        _, (_, reply) = execute(svc, "INSERT INTO t VALUES (randomblob(100000), 'big')")

        assert reply["status"] == "sql_error" and reply["error"]["code"] == "limit", reply
    finally:
        svc.close()


def test_a_check_run_without_max_db_bytes_gets_the_full_runner_ceiling_above_50mb(tmp_path, monkeypatch):
    seen = []
    real_job = sqlite_executor.Job

    def spy_job(root, path, sql, limits):
        seen.append(limits["max_db_bytes"])
        return real_job(root, path, sql, limits)

    monkeypatch.setattr(sqlite_executor, "Job", spy_job)
    svc = Service(tmp_path, ceilings={**CEILINGS, "max_db_bytes": 80 * MB})
    try:
        svc.database()

        _, (_, reply) = execute(svc, "SELECT 1")

        assert reply["status"] == "succeeded", reply
        assert seen == [80 * MB]
    finally:
        svc.close()
