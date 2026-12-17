"""Шаблоны учебной базы из интерфейса и их пробная сборка (WORK-M1A-027, срез 3)."""

from uuid import uuid4

import pytest
from django.db import ProgrammingError, connection, transaction
from people import actor, guest

from modules.audit.models import AuditEvent
from modules.environments import commands, queries, template_check
from modules.environments.exceptions import Forbidden, NotFound, ValidationError
from modules.environments.models import EnvironmentTemplate, TemplateCheck
from modules.environments.provisioner import provisioner
from modules.operations import worker
from modules.operations.exceptions import HandlerFailed
from modules.operations.models import Operation

pytestmark = pytest.mark.django_db

SCRIPT = "CREATE TABLE field (id int PRIMARY KEY, name text);\nINSERT INTO field VALUES (1, 'north');"
BROKEN = "CREATE TABLE field (id int);\nCREATE TABLE broken (;"


def author(role="content", mfa=True):
    return actor(role, user=uuid4(), mfa=mfa)


def create(script=SCRIPT, title="Поле", who=None):
    return commands.create_template(who or author(), title, "postgresql", script)


def run_check():
    op = Operation.objects.filter(kind="environments.check_template").latest("created_at")
    worker.execute(op.uuid)
    op.refresh_from_db()
    return op


def cluster_names():
    with provisioner.control() as conn:
        query = (
            "SELECT datname FROM pg_database WHERE datname ~ '^env_' "
            "UNION SELECT rolname FROM pg_roles WHERE rolname ~ '^env_'"
        )
        return {r[0] for r in conn.execute(query)}


def test_a_template_is_created_with_the_platform_version_and_queued_for_a_check():
    who = author()

    ref = create(who=who)

    tpl = EnvironmentTemplate.objects.get(uuid=ref.uuid)
    assert (tpl.title, tpl.engine, tpl.engine_version, tpl.init_script) == ("Поле", "postgresql", "18", SCRIPT)
    assert TemplateCheck.objects.get(template=tpl).status == "queued"
    op = Operation.objects.get()
    assert (op.kind, op.idempotency_key) == ("environments.check_template", f"check_template:{tpl.uuid}:1")
    event = AuditEvent.objects.get()
    assert (event.action, event.object_uuid, event.actor_uuid) == (
        "environment_template.created",
        tpl.uuid,
        who.user_uuid,
    )


@pytest.mark.parametrize(
    "who",
    [author(mfa=False), author("teacher"), author("student"), author("admin"), guest()],
    ids=["no_mfa", "teacher", "student", "admin", "guest"],
)
def test_only_the_content_author_may_create_or_recheck(who):
    tpl = create()

    with pytest.raises(Forbidden):
        create("SELECT 1;", who=who)
    with pytest.raises(Forbidden):
        commands.check_template(who, tpl.uuid)

    assert EnvironmentTemplate.objects.count() == 1


@pytest.mark.parametrize(
    ("title", "engine", "script"),
    [
        ("", "postgresql", SCRIPT),
        ("x" * 101, "postgresql", SCRIPT),
        ("Поле", "oracle", SCRIPT),
        ("Поле", "postgresql", "  \n"),
        ("Поле", "postgresql", "x" * 100_001),
        ("Поле", "postgresql", "SELECT 1;\x00"),
        ("Поле", "postgresql", "SELECT '\ud800';"),
    ],
    ids=["no_title", "long_title", "engine", "empty", "too_long", "nul", "surrogate"],
)
def test_bad_input_creates_nothing(title, engine, script):
    with pytest.raises(ValidationError):
        commands.create_template(author(), title, engine, script)

    assert not EnvironmentTemplate.objects.exists() and not Operation.objects.exists()


def test_the_same_script_twice_gives_one_template():
    first = create()

    second = create(title="Другое название")

    assert first.uuid == second.uuid
    assert (EnvironmentTemplate.objects.count(), Operation.objects.count()) == (1, 1)


def test_the_list_has_no_script_and_is_open_to_content_and_admin():
    tpl = create()

    for who in (author(), author("admin")):
        (item,) = queries.list_templates(who)
        assert (item.uuid, item.title, item.status, item.error, item.line) == (tpl.uuid, "Поле", "queued", "", None)
        assert not hasattr(item, "init_script")
    for who in (author("teacher"), author(mfa=False), guest()):
        with pytest.raises(Forbidden):
            queries.list_templates(who)


def test_a_template_without_a_check_is_listed_and_can_be_checked():
    tpl = EnvironmentTemplate.objects.create(
        engine="postgresql", engine_version="18", init_script=SCRIPT, checksum="0" * 64
    )

    assert queries.list_templates(author())[0].status == "unchecked"
    commands.check_template(author(), tpl.uuid)

    assert TemplateCheck.objects.get().status == "queued" and Operation.objects.count() == 1


def test_an_unknown_template_cannot_be_checked():
    with pytest.raises(NotFound):
        commands.check_template(author(), uuid4())


def test_app_role_adds_templates_and_cannot_change_them():
    create()
    with connection.cursor() as cur:
        cur.execute("SET LOCAL ROLE edu_app")
        cur.execute("UPDATE environments_templatecheck SET status = 'passed'")
    for sql in (
        "UPDATE environments_environmenttemplate SET init_script = 'x'",
        "DELETE FROM environments_environmenttemplate",
        "UPDATE environments_templatecheck SET template_id = 1",
        "DELETE FROM environments_templatecheck",
    ):
        with pytest.raises(ProgrammingError, match="permission denied"), transaction.atomic():
            with connection.cursor() as cur:
                cur.execute("SET LOCAL ROLE edu_app")
                cur.execute(sql)


def test_a_good_script_passes_and_leaves_nothing_in_the_cluster():
    before = cluster_names()
    create()

    op = run_check()

    assert op.status == "succeeded"
    item = queries.list_templates(author())[0]
    assert (item.status, item.error, item.line) == ("passed", "", None)
    assert cluster_names() == before


def test_a_broken_script_names_the_error_and_the_line():
    before = cluster_names()
    create(BROKEN)

    op = run_check()

    assert op.status == "succeeded"
    item = queries.list_templates(author())[0]
    assert (item.status, item.line) == ("failed", 2)
    assert "syntax error" in item.error
    assert cluster_names() == before


def test_the_script_runs_without_cluster_rights():
    create("CREATE ROLE intruder;")

    run_check()

    item = queries.list_templates(author())[0]
    assert item.status == "failed" and "permission denied" in item.error


def test_an_unreachable_cluster_is_retried_and_then_reported(settings):
    before = cluster_names()
    create()
    op = Operation.objects.get()
    real = settings.LEARNING_DB
    settings.LEARNING_DB = real | {"PORT": "1"}

    worker.execute(op.uuid)
    op.refresh_from_db()
    assert op.status == "unknown" and TemplateCheck.objects.get().status == "queued"

    with pytest.raises(HandlerFailed):
        template_check.run(op.to_ref(), attempt=3)

    settings.LEARNING_DB = real
    row = TemplateCheck.objects.get()
    assert row.status == "failed" and row.line is None
    assert row.error == template_check.UNAVAILABLE
    assert cluster_names() == before


def test_recheck_starts_a_new_run_only_after_a_failure():
    tpl = create(BROKEN)
    commands.check_template(author(), tpl.uuid)
    assert Operation.objects.count() == 1

    run_check()
    commands.check_template(author(), tpl.uuid)

    row = TemplateCheck.objects.get()
    assert (row.status, row.run, row.error, row.line) == ("queued", 2, "", None)
    assert Operation.objects.count() == 2


def test_a_passed_template_is_not_rechecked():
    tpl = create()
    run_check()

    commands.check_template(author(), tpl.uuid)

    assert TemplateCheck.objects.get().status == "passed" and Operation.objects.count() == 1


def test_a_script_that_never_ends_is_stopped_and_reported(monkeypatch):
    monkeypatch.setattr(template_check, "TRIAL_LIMIT", 2, raising=False)
    before = cluster_names()
    create("SET statement_timeout = 0;\nSELECT pg_sleep(30);")

    op = run_check()

    item = queries.list_templates(author())[0]
    assert (op.status, item.status) == ("succeeded", "failed")
    assert "дольше" in item.error
    assert cluster_names() == before


@pytest.mark.parametrize("copy", ["COPY t TO STDOUT;", "COPY t FROM STDIN;"], ids=["to_stdout", "from_stdin"])
def test_copy_through_the_client_is_a_script_error(copy):
    before = cluster_names()
    create(f"CREATE TABLE t (id int);\n{copy}")

    op = run_check()

    item = queries.list_templates(author())[0]
    assert (op.status, item.status) == ("succeeded", "failed")
    assert "COPY" in item.error
    assert cluster_names() == before


def test_a_script_cannot_make_its_database_undroppable():
    before = cluster_names()
    create("DO $$BEGIN EXECUTE format('ALTER DATABASE %I IS_TEMPLATE true', current_database()); END$$;")

    op = run_check()

    assert (op.status, queries.list_templates(author())[0].status) == ("succeeded", "passed")
    assert cluster_names() == before


def test_a_script_that_fills_the_database_over_quota_fails_the_check(settings):
    settings.LEARNING_DB_QUOTA = 1_000_000
    before = cluster_names()
    create()

    run_check()

    item = queries.list_templates(author())[0]
    assert item.status == "failed" and "квота 1 МБ" in item.error
    assert cluster_names() == before
