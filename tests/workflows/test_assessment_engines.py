"""WORK-M1B-002, срез 4: движок и версия в оценивании, критерии G1-G4. Без базы: соседи подменены."""

from types import SimpleNamespace
from uuid import uuid4

import pytest

from modules.assessment.contracts import COMPLETED, TECHNICAL_FAILURE
from modules.environments.contracts import ENGINE_VERSIONS, POSTGRESQL, SQLITE
from modules.operations.contracts import MAX_DELIVERIES
from workflows import assessment as process

SUBMISSION = uuid4()
RUN = uuid4()


def terms(engine=SQLITE, version=None, snapshot=True):
    return SimpleNamespace(
        user=uuid4(),
        snapshot=uuid4() if snapshot else None,
        engine=engine,
        engine_version=ENGINE_VERSIONS[engine] if version is None else version,
    )


@pytest.fixture
def seen(monkeypatch):
    log = SimpleNamespace(failures=[], waited=[], checked=[])
    started = SimpleNamespace(number=1, status="queued", uuid=RUN)
    monkeypatch.setattr(process.assessment, "start_run", lambda svc, sub: started)
    monkeypatch.setattr(process.assessment, "record_failure", lambda svc, run, kind: log.failures.append(kind))

    def wait(owner, snapshot):
        log.waited.append(snapshot)
        raise AssertionError("PostgreSQL check cluster must not be used")

    monkeypatch.setattr(process.environments, "check_copy", wait)
    monkeypatch.setattr(process, "_check_in_copy", lambda *args: log.checked.append(args) or COMPLETED)
    return log


def go(monkeypatch, given):
    monkeypatch.setattr(process.assignments, "get_grading_terms", lambda svc, sub: given)
    ref = SimpleNamespace(key=f"check:{SUBMISSION}")
    return process.run(ref)


@pytest.mark.parametrize("engine", [SQLITE, POSTGRESQL])
@pytest.mark.parametrize("version", ["3.0.0", "", "17", "18.0"])
def test_a_version_other_than_the_runners_defers_the_check_without_a_grade(monkeypatch, seen, engine, version):
    if ENGINE_VERSIONS[engine] == version:
        pytest.skip("pair is the pinned one")

    assert go(monkeypatch, terms(engine, version)) == TECHNICAL_FAILURE

    assert seen.failures == ["engine_version_mismatch"] and seen.checked == []


def test_an_engine_outside_the_table_defers_the_check(monkeypatch, seen):
    given = terms(SQLITE)
    given.engine = "mysql"

    assert go(monkeypatch, given) == TECHNICAL_FAILURE

    assert seen.failures == ["engine_version_mismatch"] and seen.checked == []


def test_a_sqlite_check_does_not_wait_for_the_postgres_check_cluster(monkeypatch, seen):
    assert go(monkeypatch, terms(SQLITE)) == COMPLETED

    assert len(seen.checked) == 1 and seen.waited == []


def test_a_postgres_check_still_goes_through_the_check_cluster(monkeypatch, seen):
    entered = []

    class Held:
        def __enter__(self):
            entered.append(1)
            return True

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(process.environments, "check_copy", lambda owner, snapshot: Held())

    assert go(monkeypatch, terms(POSTGRESQL)) == COMPLETED

    assert entered == [1] and len(seen.checked) == 1


def test_the_version_is_checked_before_the_snapshot(monkeypatch, seen):
    assert go(monkeypatch, terms(SQLITE, "3.0.0", snapshot=False)) == TECHNICAL_FAILURE

    assert seen.failures == ["engine_version_mismatch"]


def test_the_redelivery_limit_still_wins_over_the_version(monkeypatch, seen):
    ref = SimpleNamespace(key=f"check:{SUBMISSION}")
    monkeypatch.setattr(process.assignments, "get_grading_terms", lambda svc, sub: terms(SQLITE, "3.0.0"))

    assert process.run(ref, attempt=MAX_DELIVERIES + 1) == TECHNICAL_FAILURE

    assert seen.failures == ["internal_error"]


@pytest.mark.parametrize(("pinned", "copied"), [(SQLITE, POSTGRESQL), (POSTGRESQL, SQLITE)])
def test_a_copy_of_another_engine_than_the_submission_is_never_queried(monkeypatch, pinned, copied):
    box = SimpleNamespace(uuid=uuid4(), engine=copied, engine_version=ENGINE_VERSIONS[copied])
    log = SimpleNamespace(failures=[], dropped=[], queried=[])
    monkeypatch.setattr(process.environments, "create_check_copy", lambda owner, snapshot, run: box)
    monkeypatch.setattr(process.environments, "drop_check_copy", lambda owner, env: log.dropped.append(env))
    monkeypatch.setattr(process.assessment, "record_failure", lambda svc, run, kind: log.failures.append(kind))
    monkeypatch.setattr(process, "_wait_ready", lambda *args: None)
    monkeypatch.setattr(process, "_query", lambda *args: log.queried.append(args))

    result = process._check_in_copy(None, None, RUN, 1, terms(pinned), None)

    assert result == TECHNICAL_FAILURE
    assert log.failures == ["engine_version_mismatch"] and log.dropped == [box.uuid] and log.queried == []


@pytest.mark.parametrize("kind", ["runner_unavailable", "copy_unavailable", "internal_error", "no_snapshot", "", "x"])
def test_other_failure_kinds_have_no_note(kind):
    assert process.failure_note(kind) == ""


def test_a_version_mismatch_has_a_note_for_people():
    note = process.failure_note("engine_version_mismatch")

    assert "версия СУБД" in note and "engine_version_mismatch" not in note


def test_a_version_mismatch_note_does_not_claim_no_grade_or_promise_auto_recheck():
    note = process.failure_note("engine_version_mismatch")

    assert "оценка не выставлена" not in note and "Перепроверку назначает" not in note


def test_runner_engine_mismatch_error_is_recorded_as_engine_version_mismatch(monkeypatch):
    box = SimpleNamespace(uuid=uuid4(), generation=1, engine=SQLITE, engine_version=ENGINE_VERSIONS[SQLITE])
    job = SimpleNamespace(
        uuid=uuid4(),
        status="infra_error",
        result=SimpleNamespace(error_code="engine_mismatch", columns=[], rows=[], truncated=False),
    )
    log = SimpleNamespace(failures=[], dropped=[])
    monkeypatch.setattr(process.environments, "create_check_copy", lambda owner, snapshot, run: box)
    monkeypatch.setattr(process.environments, "drop_check_copy", lambda owner, env: log.dropped.append(env))
    monkeypatch.setattr(process, "_wait_ready", lambda *args: None)
    monkeypatch.setattr(process.checks, "get_checks", lambda svc, run: [SimpleNamespace(key="c1", query="SELECT 1")])
    monkeypatch.setattr(process.execution, "run", lambda *args: job)
    monkeypatch.setattr(process.assessment, "record_failure", lambda svc, run, kind: log.failures.append(kind))

    result = process._check_in_copy(None, None, RUN, 1, terms(SQLITE), None)

    assert result == TECHNICAL_FAILURE
    assert log.failures == ["engine_version_mismatch"] and log.dropped == [box.uuid]
