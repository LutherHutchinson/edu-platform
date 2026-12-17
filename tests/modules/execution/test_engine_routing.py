"""WORK-M1B-002, срез 2: маршрутизация по движку на стороне шлюза, критерии R1-R4"""

import pytest
from django.conf import settings

from modules.environments.contracts import CHECK, ENGINE_VERSIONS, POSTGRESQL, PRACTICE, SANDBOX, SQLITE, EnvTarget
from modules.execution import commands, jobs
from modules.execution.routing import EngineRefused, resolve

SQLITE_VERSION = ENGINE_VERSIONS[SQLITE]


def target(engine=SQLITE, version=SQLITE_VERSION, kind=PRACTICE):
    return EnvTarget("env_0123456789abcdef", 1, "00000000-0000-0000-0000-000000000001", engine, version, kind)


def test_the_table_holds_exactly_the_known_pairs():
    assert ENGINE_VERSIONS == {POSTGRESQL: "18", SQLITE: SQLITE_VERSION}


@pytest.mark.parametrize(
    ("kind", "engine", "url_setting", "key_setting"),
    [
        (PRACTICE, POSTGRESQL, "RUNNER_URL", "RUNNER_CAPABILITY_KEY"),
        (SANDBOX, POSTGRESQL, "RUNNER_URL", "RUNNER_CAPABILITY_KEY"),
        (CHECK, POSTGRESQL, "CHECK_RUNNER_URL", "CHECK_RUNNER_CAPABILITY_KEY"),
        (PRACTICE, SQLITE, "SQLITE_RUNNER_URL", "SQLITE_RUNNER_CAPABILITY_KEY"),
        (SANDBOX, SQLITE, "SQLITE_RUNNER_URL", "SQLITE_RUNNER_CAPABILITY_KEY"),
        (CHECK, SQLITE, "SQLITE_RUNNER_URL", "SQLITE_RUNNER_CAPABILITY_KEY"),
    ],
)
def test_each_pair_goes_to_its_own_runner(kind, engine, url_setting, key_setting):
    url, key = resolve(kind, engine, ENGINE_VERSIONS[engine])

    assert (url, key) == (getattr(settings, url_setting), getattr(settings, key_setting))


def test_the_runners_have_different_keys():
    keys = {settings.RUNNER_CAPABILITY_KEY, settings.CHECK_RUNNER_CAPABILITY_KEY, settings.SQLITE_RUNNER_CAPABILITY_KEY}

    assert len(keys) == 3


@pytest.mark.parametrize(
    ("kind", "engine", "version"),
    [
        (PRACTICE, "mysql", "8"),
        (PRACTICE, "SQLite", SQLITE_VERSION),
        (PRACTICE, " sqlite", SQLITE_VERSION),
        (PRACTICE, "sqlite ", SQLITE_VERSION),
        (PRACTICE, "", ""),
        (PRACTICE, None, None),
        (PRACTICE, 3, SQLITE_VERSION),
        (PRACTICE, SQLITE, "3.0.0"),
        (PRACTICE, SQLITE, "18"),
        (PRACTICE, SQLITE, SQLITE_VERSION + " "),
        (PRACTICE, SQLITE, None),
        (PRACTICE, POSTGRESQL, SQLITE_VERSION),
        (PRACTICE, POSTGRESQL, "17"),
        (CHECK, SQLITE, "3.0.0"),
        (CHECK, SQLITE, None),
        ("unknown", POSTGRESQL, "18"),
        ("unknown", SQLITE, SQLITE_VERSION),
    ],
)
def test_an_unknown_pair_is_refused(kind, engine, version):
    with pytest.raises(EngineRefused):
        resolve(kind, engine, version)


class Spy:
    def __init__(self):
        self.calls = []
        self.finished = []

    def client(self, kind, engine, version):
        resolve(kind, engine, version)
        self.calls.append((kind, engine, version))
        return self

    def execute(self, req):
        self.calls.append(req)
        raise AssertionError("runner must not be called")


@pytest.fixture
def spy(monkeypatch):
    spy = Spy()
    monkeypatch.setattr(commands, "client", spy.client)
    monkeypatch.setattr(jobs, "finish", lambda job, status, **kw: spy.finished.append((status, kw)) or job)
    return spy


@pytest.mark.parametrize(
    "engine, version, kind", [("mysql", "8", PRACTICE), (SQLITE, "3.0.0", PRACTICE), (SQLITE, "3.0.0", CHECK)]
)
def test_a_refused_pair_never_reaches_a_runner_and_is_recorded(spy, engine, version, kind):
    class Job:
        uuid = "00000000-0000-0000-0000-000000000002"

    commands._send(Job(), target(engine, version, kind), "SELECT 1", None)

    assert spy.calls == []
    assert spy.finished[0][0] == "infra_error" and spy.finished[0][1]["code"] == "engine_not_allowed"


def test_the_request_carries_the_engine_of_the_environment_record(monkeypatch):
    sent = []

    class Fake:
        def execute(self, req):
            sent.append(req)
            raise commands.RunnerUnavailable(sent=False)

    monkeypatch.setattr(commands, "client", lambda kind, engine, version: Fake())
    monkeypatch.setattr(jobs, "finish", lambda job, status, **kw: job)

    class Job:
        uuid = "00000000-0000-0000-0000-000000000003"

    commands._send(Job(), target(), "SELECT 1", None)

    assert (sent[0]["engine"], sent[0]["engine_version"]) == (SQLITE, SQLITE_VERSION)


def test_sessions_are_not_opened_for_sqlite(monkeypatch):
    monkeypatch.setattr(commands.environments, "target", lambda *a: target())

    with pytest.raises(commands.ValidationError, match="sessions"):
        commands.open_session(object(), "00000000-0000-0000-0000-000000000009", 1)


def test_an_unknown_engine_template_is_not_creatable():
    from modules.environments import commands as env_commands
    from modules.environments.exceptions import ValidationError

    with pytest.raises(ValidationError):
        env_commands._check_template_input("title", "oracle", "CREATE TABLE t (a)")


def test_a_student_cannot_pass_an_engine_to_run():
    import inspect

    names = set(inspect.signature(commands.run).parameters)

    assert not names & {"engine", "engine_version", "runner", "url"}


def test_a_refused_pair_does_not_break_the_state_read(monkeypatch):
    from modules.execution import queries

    class Job:
        uuid = "00000000-0000-0000-0000-000000000004"
        generation_id = "00000000-0000-0000-0000-000000000001"

    seen = []
    monkeypatch.setattr(queries.environments, "generation_target", lambda *a: target("mysql", "8"))
    monkeypatch.setattr(queries.jobs, "finish", lambda job, status, **kw: seen.append(status) or job)

    queries._reconcile(object(), Job())

    assert seen == ["unknown"]


def test_a_refused_pair_does_not_break_cancel(monkeypatch):
    class Job:
        uuid = "00000000-0000-0000-0000-000000000005"
        generation_id = "00000000-0000-0000-0000-000000000001"
        status = "running"

    seen = []
    monkeypatch.setattr(commands.jobs, "own", lambda *a: Job())
    monkeypatch.setattr(commands.environments, "generation_target", lambda *a: target("mysql", "8"))
    monkeypatch.setattr(commands.jobs, "finish", lambda job, status, **kw: seen.append(status) or job)
    monkeypatch.setattr(commands.jobs, "to_ref", lambda job: "ref")

    assert commands.cancel(object(), "x") == "ref"
    assert seen == ["unknown"]
