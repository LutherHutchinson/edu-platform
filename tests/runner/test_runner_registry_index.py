import pytest

from edu_runner.registry import Registry

OWNER = ("db_1", 1)


@pytest.fixture
def registry(tmp_path):
    return Registry(tmp_path / "registry.sqlite")


@pytest.mark.parametrize(
    "call",
    [lambda r: r.blocked(OWNER[0]), lambda r: r.suspects(), lambda r: r.session_suspects()],
    ids=["blocked", "suspects", "session_suspects"],
)
def test_frequent_queries_do_not_scan_the_whole_registry(registry, call):
    seen = []
    registry._db.set_trace_callback(seen.append)
    call(registry)
    registry._db.set_trace_callback(None)

    plan = " ".join(row[3] for row in registry._db.execute(f"EXPLAIN QUERY PLAN {seen[0]}"))

    assert "USING" in plan and "INDEX" in plan, plan
