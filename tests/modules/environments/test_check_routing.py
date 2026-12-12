"""Среды check создаются, выполняются и удаляются в кластере проверок (WORK-M1A-025, срез 2)."""

from dataclasses import replace
from uuid import uuid4

import pytest
from check_support import fresh_copy
from cluster_support import clean_cluster, db_of, make_ready, prov, run_provision  # noqa: F401
from django.conf import settings

from modules.environments import commands, queries
from modules.environments.models import EnvironmentGeneration
from modules.environments.provisioner import check_provisioner
from modules.execution import commands as execution
from modules.operations import worker
from modules.operations.models import Operation
from shared.actor import Role

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("clean_cluster")]


def serviced(who):
    return replace(who, roles=(Role("service"),))


def check_env():
    """Среда check из свежего снимка, ещё не построенная."""
    _, who, ref = make_ready()
    token = uuid4()
    commands.freeze(who, ref.uuid, ref.generation, token)
    snap = commands.snapshot(who, ref.uuid, token)
    commands.unfreeze(who, ref.uuid, token)
    return who, ref, commands.create_check_copy(who, snap.uuid, uuid4())


def provision_as_is(box):
    """Провижининг без ожидания копии, как у воркера."""
    gen = EnvironmentGeneration.objects.get(environment__uuid=box.uuid, number=1)
    worker.execute(Operation.objects.get(kind="environments.provision", idempotency_key=f"provision:{gen.uuid}").uuid)


def assert_nowhere_in_learning(who, box):
    assert queries.get(serviced(who), box.uuid).status == "provisioning"
    assert not prov.exists(db_of(box))


def test_check_environment_is_built_in_the_check_cluster_only():
    who, _, box = check_env()

    run_provision(box, 1)

    assert check_provisioner.ready(db_of(box))
    assert not prov.exists(db_of(box))
    assert queries.get(serviced(who), box.uuid).status == "ready"
    assert [t.name for t in queries.catalog(serviced(who), box.uuid)] == ["field"]


def test_check_run_goes_to_the_check_runner(serve, settings):
    serve()
    settings.RUNNER_URL = "http://127.0.0.1:9"
    who, _, box = check_env()
    run_provision(box, 1)

    job = execution.run(serviced(who), box.uuid, 1, "SELECT name FROM field", None, "check-1")

    assert (job.status, job.result.rows) == ("succeeded", [["one"]])


def test_student_run_does_not_go_to_the_check_runner(serve, settings):
    serve()
    settings.CHECK_RUNNER_URL = "http://127.0.0.1:9"
    _, who, ref = make_ready()

    job = execution.run(who, ref.uuid, 1, "SELECT name FROM field", None, "mine-1")

    assert (job.status, job.result.rows) == ("succeeded", [["one"]])


def test_dropping_a_check_environment_removes_it_from_the_check_cluster():
    who, ref, box = check_env()
    run_provision(box, 1)
    assert check_provisioner.exists(db_of(box))

    commands.drop_check_copy(serviced(who), box.uuid)
    gen = EnvironmentGeneration.objects.get(environment__uuid=box.uuid, number=1)
    worker.execute(Operation.objects.get(kind="environments.drop", idempotency_key=f"drop:{gen.uuid}").uuid)

    assert not check_provisioner.exists(gen.db_name)
    assert prov.exists(db_of(ref))


def test_snapshot_missing_from_the_copy_is_not_built_in_the_learning_cluster():
    fresh_copy()
    who, _, box = check_env()

    provision_as_is(box)

    assert_nowhere_in_learning(who, box)
    assert not check_provisioner.exists(db_of(box))


def test_unreachable_check_cluster_has_no_fallback(monkeypatch):
    who, _, box = check_env()
    monkeypatch.setitem(settings.CHECK_DB, "PORT", "9")

    provision_as_is(box)

    assert_nowhere_in_learning(who, box)
