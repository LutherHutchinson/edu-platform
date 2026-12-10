import threading
from pathlib import Path

import pytest
import yaml

from loadtest import driver, plan, stats
from loadtest.stats import Sample

PLAN = Path(__file__).resolve().parents[2] / "tools/loadtest/scenarios.yaml"


def write(tmp_path, data):
    path = tmp_path / "plan.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


def scenario(**kw):
    return {"id": "s", "slice": 1, "users": 2, "thresholds": {"p95_ms": 100}} | kw


@pytest.mark.parametrize(("q", "want"), [(50, 5), (95, 10), (99, 10), (100, 10), (10, 1)])
def test_percentile_is_the_nearest_rank(q, want):
    assert stats.percentile(list(range(10, 0, -1)), q) == want


def test_percentile_of_one_value_and_of_nothing():
    assert stats.percentile([7.5], 99) == 7.5
    with pytest.raises(ValueError):
        stats.percentile([], 95)


@pytest.mark.parametrize("q", [0, -1, 101])
def test_percentile_rejects_a_rank_outside_the_range(q):
    with pytest.raises(ValueError):
        stats.percentile([1, 2], q)


def test_summary_counts_kinds_and_takes_percentiles_of_successes_only():
    samples = [Sample(float(i), "ok") for i in range(1, 101)] + [Sample(9999.0, "RateLimited")] * 3

    got = stats.summarize(samples)

    assert (got["count"], got["ok"], got["errors"]) == (103, 100, {"RateLimited": 3})
    assert (got["p50"], got["p95"], got["p99"]) == (50.0, 95.0, 99.0)


def test_summary_without_successes_has_no_percentiles():
    got = stats.summarize([Sample(1.0, "Boom")])

    assert (got["ok"], got["p50"], got["p95"], got["p99"]) == (0, None, None, None)


def test_every_user_runs_every_iteration_at_the_same_time():
    gate = threading.Barrier(5, timeout=5)

    def task(user, i):
        if i == 0:
            gate.wait()
        return "ok"

    got = driver.run_users(task, users=5, iterations=3)

    assert len(got) == 15
    assert {s.kind for s in got} == {"ok"}


def test_each_user_gets_its_own_number():
    seen = []

    def task(user, i):
        seen.append((user, i))
        return "ok"

    driver.run_users(task, users=3, iterations=2)

    assert sorted(seen) == [(u, i) for u in range(3) for i in range(2)]


def test_a_raised_error_is_a_sample_of_its_class_and_does_not_stop_the_others():
    def task(user, i):
        if user == 0:
            raise KeyError("x")
        return "ok"

    got = driver.run_users(task, users=3, iterations=2)

    assert sorted(s.kind for s in got) == ["KeyError", "KeyError", "ok", "ok", "ok", "ok"]


def test_the_duration_is_measured_in_milliseconds():
    done = threading.Event()

    def task(user, i):
        done.wait(0.05)
        return "ok"

    (sample,) = driver.run_users(task, users=1, iterations=1)

    assert 40 <= sample.ms < 1000


def test_cleanup_runs_in_every_user_thread_after_its_work():
    closed = []

    driver.run_users(lambda u, i: "ok", users=4, iterations=2, cleanup=lambda: closed.append(threading.get_ident()))

    assert len(closed) == 4 and len(set(closed)) == 4


def test_warmup_is_dropped_and_each_repeat_is_summarized():
    calls = []

    def task(user, i):
        calls.append(1)
        return "ok"

    got = driver.measure(task, users=2, iterations=3, warmup=1, repeats=3)

    assert len(got) == 3
    assert all(s["count"] == 6 for s in got)
    assert len(calls) == 6 * 4


@pytest.mark.parametrize(("users", "iterations"), [(0, 1), (1, 0), (-1, 1)])
def test_a_run_needs_users_and_iterations(users, iterations):
    with pytest.raises(ValueError):
        driver.run_users(lambda u, i: "ok", users=users, iterations=iterations)


def test_the_committed_plan_is_valid_and_fixes_the_thresholds_of_the_passport():
    got = plan.load_plan(PLAN)

    ids = {s["id"]: s for s in got["scenarios"]}
    expected = {"limits", "sql_users", "sql_sessions", "sql_sessions_peak", "submit", "assessment", "provision", "soak"}
    peak = {"login_peak", "sql_users_peak", "provision_peak", "submit_peak", "assessment_peak", "soak_peak"}
    assert set(ids) == expected | peak
    assert {ids[name]["users"] for name in peak} == {120}
    assert got["repeats"] == 3
    assert (ids["sql_users"]["users"], ids["sql_sessions"]["users"]) == (60, 65)
    assert ids["sql_sessions_peak"]["users"] == 130
    assert ids["sql_users"]["thresholds"] == {"p95_ms": 2000, "unknown_share": 0.05}
    assert ids["assessment"]["thresholds"] == {"p95_ms": 30000}
    assert {n["id"] for n in got["not_applicable"]} == {"pages", "python", "exam"}


def test_a_plan_loads_from_a_file(tmp_path):
    path = write(tmp_path, {"repeats": 3, "scenarios": [scenario()], "not_applicable": []})

    assert plan.load_plan(path)["scenarios"][0]["id"] == "s"


@pytest.mark.parametrize(
    "change",
    [
        {"users": 0},
        {"users": "many"},
        {"slice": 5},
        {"thresholds": {}},
        {"thresholds": {"p95_ms": 0}},
        {"thresholds": {"p95_ms": "fast"}},
        {"thresholds": {"p50_ms": 10}},
        {"id": ""},
        {"duration_s": -5},
    ],
)
def test_a_scenario_with_bad_values_is_refused(tmp_path, change):
    path = write(tmp_path, {"repeats": 3, "scenarios": [scenario(**change)], "not_applicable": []})

    with pytest.raises(plan.PlanError):
        plan.load_plan(path)


@pytest.mark.parametrize(
    "data",
    [
        {"repeats": 2, "scenarios": [scenario()], "not_applicable": []},
        {"repeats": 3, "scenarios": [], "not_applicable": []},
        {"repeats": 3, "scenarios": [scenario(), scenario()], "not_applicable": []},
        {"repeats": 3, "scenarios": [scenario()], "not_applicable": [{"id": "x"}]},
        {"repeats": 3, "scenarios": [scenario()], "not_applicable": [{"id": "s", "reason": "dup"}]},
        {"scenarios": [scenario()]},
        ["not", "a", "mapping"],
    ],
)
def test_a_bad_plan_is_refused(tmp_path, data):
    with pytest.raises(plan.PlanError):
        plan.load_plan(write(tmp_path, data))


def summary(p95=None, ok=10, **errors):
    return {"count": ok + sum(errors.values()), "ok": ok, "errors": errors, "p50": p95, "p95": p95, "p99": p95}


def test_all_repeats_within_the_threshold_pass():
    assert plan.judge([summary(900), summary(1000), summary(1500)], {"p95_ms": 2000}) == "Passed"


def test_some_repeats_over_the_threshold_is_a_conditional_pass():
    assert plan.judge([summary(900), summary(2500), summary(1500)], {"p95_ms": 2000}) == "Conditional Pass"


def test_every_repeat_over_the_threshold_fails():
    assert plan.judge([summary(2100), summary(2500), summary(9000)], {"p95_ms": 2000}) == "Failed"


def test_a_repeat_without_successes_cannot_pass_a_latency_threshold():
    assert plan.judge([summary(None, ok=0, Boom=3)] * 3, {"p95_ms": 2000}) == "Failed"


def test_a_lost_result_fails_whatever_the_latency():
    got = plan.judge([summary(10), summary(10), summary(10, Lost=1)], {"p95_ms": 2000, "lost_results": 0})

    assert got == "Failed"


def test_only_expected_error_kinds_are_not_losses():
    runs = [summary(10, RateLimited=5)] * 3

    assert plan.judge(runs, {"lost_results": 0}, allowed=("RateLimited",)) == "Passed"
    assert plan.judge(runs, {"lost_results": 0}) == "Failed"


def test_the_other_p95_threshold_is_checked_against_the_given_value():
    assert plan.judge([summary(10)] * 3, {"other_p95_ms": 500}, other_p95=[100.0, 200.0, 300.0]) == "Passed"
    assert plan.judge([summary(10)] * 3, {"other_p95_ms": 500}, other_p95=[100.0, 700.0, 800.0]) == "Conditional Pass"
    assert plan.judge([summary(10)] * 3, {"other_p95_ms": 500}, other_p95=[600.0, 700.0, 800.0]) == "Failed"


def test_no_runs_are_an_inconclusive_result():
    assert plan.judge([], {"p95_ms": 2000}) == "Inconclusive"


def test_results_are_saved_as_json_where_the_environment_says(tmp_path, monkeypatch):
    monkeypatch.setenv("LOAD_RESULTS_DIR", str(tmp_path / "out"))

    plan.save("limits", {"verdict": "Passed"})

    assert (tmp_path / "out" / "limits.json").read_text(encoding="utf-8").strip().startswith("{")


def test_results_are_not_saved_without_a_directory(tmp_path, monkeypatch):
    monkeypatch.delenv("LOAD_RESULTS_DIR", raising=False)
    monkeypatch.chdir(tmp_path)

    plan.save("limits", {"verdict": "Passed"})

    assert list(tmp_path.iterdir()) == []


def test_unknown_share_over_the_limit_fails_even_when_latency_is_fine():
    got = [summary(900, ok=80, unknown=20)] * 3

    assert plan.judge(got, {"p95_ms": 2000, "unknown_share": 0.1}, allowed=("unknown",)) == "Failed"


def test_unknown_share_within_the_limit_passes():
    got = [summary(900, ok=95, unknown=5)] * 3

    assert plan.judge(got, {"p95_ms": 2000, "unknown_share": 0.1}, allowed=("unknown",)) == "Passed"


@pytest.mark.parametrize("value", [-0.1, 1.5, "0.1", True])
def test_unknown_share_must_be_a_fraction(tmp_path, value):
    path = tmp_path / "plan.yaml"
    path.write_text(
        f"repeats: 3\nscenarios:\n  - id: a\n    slice: 1\n    users: 1\n    thresholds: {{unknown_share: {value!r}}}\n"
    )

    with pytest.raises(plan.PlanError):
        plan.load_plan(path)
