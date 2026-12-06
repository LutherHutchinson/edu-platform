"""Режим Statement на настоящем учебном кластере (WORK-M1A-001, срез 2)."""

import json
import secrets
import time
from pathlib import Path
from uuid import uuid4

from concurrency import together
from django.conf import settings
from runner_support import LIMITS, cap, get, poll, rows_of, run

from edu_runner.cluster import role_password
from modules.environments import provisioner as platform


def test_role_password_matches_the_platform():
    name = f"env_{secrets.token_hex(8)}"

    assert role_password(settings.LEARNING_ROLE_KEY.encode(), name) == platform.role_password(name)


# F-RUN-01
def test_short_query_returns_typed_result_inline(serve, env):
    url = serve()

    _, (status, data) = run(url, env, "SELECT id, n, s, id > 1 AS flag FROM t ORDER BY id")

    assert status == 200
    assert data["status"] == "succeeded"
    assert [c["name"] for c in data["columns"]] == ["id", "n", "s", "flag"]
    assert [c["type"] for c in data["columns"]] == ["int4", "numeric", "text", "bool"]
    assert data["rows"] == [[1, "1.10", "north", False], [2, None, None, True]]
    assert (data["row_count"], data["truncated"]) == (2, False)


def test_numeric_keeps_every_digit_and_dates_are_text(serve, env):
    url = serve()
    sql = "SELECT 12345678901234567890.123456789::numeric AS n, 0.1::float8 AS f, DATE '2026-01-02' AS d"

    _, (_, data) = run(url, env, sql)

    assert data["rows"] == [["12345678901234567890.123456789", 0.1, "2026-01-02"]]


def test_query_runs_as_the_environment_role(serve, env):
    url = serve()

    _, (_, data) = run(url, env, "SELECT current_user, current_database()")

    assert data["rows"] == [[env, env]]


def test_dml_is_committed_and_has_no_columns(serve, env, prov):
    url = serve()

    _, (status, data) = run(url, env, "INSERT INTO sink VALUES (1), (2)")

    assert status == 200
    assert (data["status"], data["columns"], data["rows"], data["row_count"]) == ("succeeded", [], [], 2)
    assert rows_of(prov, env, "SELECT count(*) FROM sink") == [(2,)]


# F-RUN-02
def test_long_query_is_accepted_and_finishes_by_status(serve, env):
    url = serve()

    eid, (status, data) = run(url, env, "SELECT pg_sleep(1), 7 AS x", wait_ms=0)
    finished = poll(url, env, eid)

    assert (status, data["status"]) == (202, "running")
    assert finished[0] == 200
    assert finished[1]["status"] == "succeeded"
    assert finished[1]["rows"][0][1] == 7


# F-RUN-03
def test_sql_error_has_database_diagnostics(serve, env):
    url = serve()

    _, (status, data) = run(url, env, "SELEC 1")

    assert status == 200
    assert data["status"] == "sql_error"
    assert data["error"]["code"] == "42601"
    assert "syntax error" in data["error"]["message"]
    assert "rows" not in data


def test_student_cannot_read_server_catalogs_of_other_roles(serve, env):
    url = serve()

    _, (_, data) = run(url, env, "SELECT * FROM pg_authid")

    assert (data["status"], data["error"]["code"]) == ("sql_error", "42501")


# F-RUN-04
def test_unreachable_cluster_is_an_infrastructure_error(serve, env):
    url = serve(port=1)

    _, (status, data) = run(url, env, "SELECT 1")

    assert status == 200
    assert data["status"] == "infra_error"
    assert data["error"]["code"] == "unavailable"
    assert "SELECT" not in json.dumps(data)


# F-RUN-12
def test_dropped_database_is_an_infrastructure_error(serve, env, prov):
    name = env
    prov.drop(name)
    url = serve()

    _, (_, data) = run(url, name, "INSERT INTO sink VALUES (1)")

    assert (data["status"], data["error"]["code"]) == ("infra_error", "unavailable")


# F-RUN-05
def test_empty_result_is_success_with_columns(serve, env):
    url = serve()

    _, (_, data) = run(url, env, "SELECT id, s FROM t WHERE false")

    assert (data["status"], data["rows"], data["row_count"], data["truncated"]) == ("succeeded", [], 0, False)
    assert [c["name"] for c in data["columns"]] == ["id", "s"]


# F-RUN-08
def test_result_is_cut_by_rows(serve, env):
    url = serve()

    _, (_, data) = run(url, env, "SELECT id FROM big ORDER BY id", limits={**LIMITS, "max_rows": 5})

    assert (data["row_count"], data["truncated"]) == (5, True)
    assert [r[0] for r in data["rows"]] == [1, 2, 3, 4, 5]


def test_result_is_cut_by_bytes(serve, env):
    url = serve()

    _, (_, data) = run(url, env, "SELECT id, pad FROM big ORDER BY id", limits={**LIMITS, "max_bytes": 500})

    assert data["truncated"] is True
    assert 0 < data["row_count"] < 100
    assert len(json.dumps(data["rows"])) <= 500


def test_exact_limit_is_not_truncated(serve, env):
    url = serve()

    _, (_, data) = run(url, env, "SELECT id FROM t", limits={**LIMITS, "max_rows": 2})

    assert (data["row_count"], data["truncated"]) == (2, False)


# F-RUN-09
def test_two_simultaneous_posts_execute_once(serve, env, prov):
    url = serve()
    eid = str(uuid4())

    results = together(lambda: run(url, env, "INSERT INTO sink VALUES (1)", eid=eid)[1])

    assert {r[1]["status"] for r in results} <= {"running", "succeeded"}
    assert poll(url, env, eid)[1]["status"] == "succeeded"
    assert rows_of(prov, env, "SELECT count(*) FROM sink") == [(1,)]


def test_repeated_post_after_finish_returns_the_result_without_rerun(serve, env, prov):
    url = serve()
    eid, _ = run(url, env, "INSERT INTO sink VALUES (1)")

    _, (status, data) = run(url, env, "INSERT INTO sink VALUES (1)", eid=eid)

    assert (status, data["status"], data["row_count"]) == (200, "succeeded", 1)
    assert rows_of(prov, env, "SELECT count(*) FROM sink") == [(1,)]


# ADR-003: строки результата на диск не пишутся, статус переживает перезапуск
def test_rows_are_not_stored_and_status_survives_restart(serve, env, tmp_path):
    path = tmp_path / "persist.sqlite"
    first = serve(path=path)
    marker = f"secret-{secrets.token_hex(6)}"
    eid, _ = run(first, env, f"SELECT '{marker}' AS v")

    second = serve(path=path)
    status, data = get(second, eid, cap(eid, db=env))

    assert status == 200
    assert data["status"] == "succeeded"
    assert "rows" not in data
    assert all(marker.encode() not in f.read_bytes() for f in Path(tmp_path).glob("persist.sqlite*"))


def test_error_text_of_the_student_query_is_not_logged(serve, env, caplog):
    url = serve()
    marker = f"table_{secrets.token_hex(6)}"

    with caplog.at_level("DEBUG"):
        run(url, env, f"SELECT * FROM {marker}")

    assert marker not in caplog.text


def test_huge_result_is_cut_without_loading_it(serve, env):
    url = serve()

    started = time.monotonic()
    _, (_, data) = run(url, env, "SELECT g FROM generate_series(1, 3000000) g", limits={**LIMITS, "max_rows": 5})

    assert (data["row_count"], data["truncated"]) == (5, True)
    assert time.monotonic() - started < 10


def test_cut_result_does_not_abort_the_statement(serve, env, prov):
    url = serve()

    _, (_, data) = run(
        url,
        env,
        "INSERT INTO sink SELECT g FROM generate_series(1, 50) g RETURNING id",
        limits={**LIMITS, "max_rows": 3},
    )

    assert (data["status"], data["truncated"]) == ("succeeded", True)
    assert rows_of(prov, env, "SELECT count(*) FROM sink") == [(50,)]
