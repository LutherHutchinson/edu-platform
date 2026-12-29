import pytest
from django.db import connection
from django.test.utils import setup_databases, teardown_databases
from env_support import offering, student
from runner_env import SCRIPT, Runner, make_database

from modules.environments import commands as environments
from modules.environments.contracts import READY
from modules.environments.models import Environment, EnvironmentGeneration
from modules.environments.provisioner import PostgresProvisioner


@pytest.fixture(scope="session")
def django_db_setup(django_test_environment, django_db_blocker):
    # штатная фикстура создаёт тестовую БД, только если выбраны тесты с django_db, иначе committed попадёт в рабочую
    with django_db_blocker.unblock():
        cfg = setup_databases(verbosity=0, interactive=False, aliases={"default"})
    yield
    with django_db_blocker.unblock():
        teardown_databases(cfg, verbosity=0)


def clear_audit():
    # Django flush делает TRUNCATE, который триггер audit запрещает даже владельцу
    with connection.cursor() as cur:
        if "audit_auditevent" in connection.introspection.table_names(cur):
            cur.execute("ALTER TABLE audit_auditevent DISABLE TRIGGER USER")
            cur.execute("TRUNCATE audit_auditevent")
            cur.execute("ALTER TABLE audit_auditevent ENABLE TRIGGER USER")


def clear_academic():
    with connection.cursor() as cur:
        if "courses_coursedefinition" in connection.introspection.table_names(cur):
            for table in (
                "deadline",
                "availabilityrule",
                "enrollment",
                "joinrequest",
                "invitecode",
                "courseteacherassignment",
                "offeringgroup",
                "courseoffering",
                "courserelease",
                "coursedefinition",
            ):
                cur.execute(f"DELETE FROM courses_{table}")
        if "academic_structure_group" in connection.introspection.table_names(cur):
            cur.execute("DELETE FROM academic_structure_studenttransfer")
            cur.execute("DELETE FROM academic_structure_groupmembership")
            cur.execute("DELETE FROM academic_structure_group")


def clear_operations():
    with connection.cursor() as cur:
        if "operations_operation" in connection.introspection.table_names(cur):
            for table in ("operation", "outboxmessage", "inboxmessage"):
                cur.execute(f"DELETE FROM operations_{table}")


def clear_execution():
    with connection.cursor() as cur:
        if "execution_executionjob" in connection.introspection.table_names(cur):
            for table in ("executionresult", "executionattempt", "executionjob", "sqlsession"):
                cur.execute(f"DELETE FROM execution_{table}")


def clear_knowledge():
    with connection.cursor() as cur:
        if "knowledge_lecture" in connection.introspection.table_names(cur):
            # составной FK на текущую версию мешает удалять версии раньше материала
            cur.execute("UPDATE knowledge_lecture SET current_version = NULL")
            cur.execute("UPDATE knowledge_referencearticle SET current_version = NULL")
            for table in ("lectureversion", "lecture", "referencearticleversion", "referencearticle"):
                cur.execute(f"DELETE FROM knowledge_{table}")


def clear_storage():
    with connection.cursor() as cur:
        if "storage_uploadsession" in connection.introspection.table_names(cur):
            cur.execute("DELETE FROM storage_uploadsession")
            cur.execute("DELETE FROM storage_fileversion")


def clear_assessment():
    with connection.cursor() as cur:
        if "assessment_grade" in connection.introspection.table_names(cur):
            # неизменяемые таблицы триггер не даёт чистить даже владельцу
            for table in ("criterionresult", "assessmentrun", "graderevision", "grade", "testset", "criteriaversion"):
                cur.execute(f"ALTER TABLE assessment_{table} DISABLE TRIGGER USER")
                cur.execute(f"DELETE FROM assessment_{table}")
                cur.execute(f"ALTER TABLE assessment_{table} ENABLE TRIGGER USER")


def clear_assignments():
    with connection.cursor() as cur:
        if "assignments_assignment" in connection.introspection.table_names(cur):
            # неизменяемую отправку триггер не даёт удалить даже владельцу
            for table in ("submissionartifact", "submission"):
                cur.execute(f"ALTER TABLE assignments_{table} DISABLE TRIGGER USER")
                cur.execute(f"DELETE FROM assignments_{table}")
                cur.execute(f"ALTER TABLE assignments_{table} ENABLE TRIGGER USER")
            for table in (
                "attemptanswer",
                "attempt",
                "latepolicyversion",
                "assignmentversion",
                "assignment",
                "assignmentseries",
            ):
                cur.execute(f"DELETE FROM assignments_{table}")


def clear_content():
    with connection.cursor() as cur:
        if "content_management_contentrelease" in connection.introspection.table_names(cur):
            cur.execute("DELETE FROM content_management_contentrelease")


def clear_projects():
    with connection.cursor() as cur:
        if "projects_project" in connection.introspection.table_names(cur):
            for table in (
                "stagesubmission",
                "stageclosure",
                "projectcheckpoint",
                "projectcontextchange",
                "project",
                "projecttopic",
                "projectstage",
            ):
                cur.execute(f"DELETE FROM projects_{table}")


def clear_environments():
    with connection.cursor() as cur:
        if "environments_environment" in connection.introspection.table_names(cur):
            for table in (
                "environmentcatalog",
                "environmentgeneration",
                "snapshot",
                "environment",
                "workspace",
                "templatecheck",
                "environmenttemplate",
            ):
                cur.execute(f"DELETE FROM environments_{table}")


def clear_identity():
    with connection.cursor() as cur:
        if "identity_user" in connection.introspection.table_names(cur):
            for table in (
                "identity_passwordresettoken",
                "identity_roleassignment",
                "identity_totpdevice",
                "identity_loginthrottle",
                "django_session",
            ):
                cur.execute(f"DELETE FROM {table}")
            cur.execute("DELETE FROM identity_user")


@pytest.fixture
def committed(django_db_setup, django_db_blocker):
    """Настоящие транзакции вместо отката теста; таблицы чистятся вручную."""
    with django_db_blocker.unblock():
        # очистка необратима, поэтому только в тестовой БД
        assert connection.settings_dict["NAME"].startswith("test_"), "committed requires the test database"
        yield
        clear_audit()
        clear_content()
        clear_projects()
        clear_assessment()
        clear_assignments()
        clear_knowledge()
        clear_storage()
        clear_academic()
        clear_execution()
        clear_environments()
        clear_identity()
        clear_operations()


@pytest.fixture
def runner(tmp_path):
    started = []

    def start(**options):
        item = Runner(tmp_path / f"registry{len(started)}.sqlite", **options)
        started.append(item)
        return item

    yield start
    for item in started:
        item.stop()


@pytest.fixture
def serve(runner, settings):
    """Запускает оба runner и направляет на них платформу; возвращает студенческий."""

    def start(**options):
        srv = runner(**options)
        settings.RUNNER_URL = srv.url
        settings.CHECK_RUNNER_URL = runner(check=True).url
        return srv

    return start


@pytest.fixture
def database():
    prov = PostgresProvisioner()
    names = []

    def make():
        names.append(make_database(prov))
        return names[-1]

    yield make
    for name in names:
        prov.drop(name)


class Ready:
    def __init__(self, user, actor, ref, db_name):
        self.user, self.actor, self.ref, self.db_name = user, actor, ref, db_name


@pytest.fixture
def ready():
    """Готовая среда владельца с настоящей базой в учебном кластере."""
    prov = PostgresProvisioner()
    names = []

    def make():
        user, who = student()
        ref = environments.open_sandbox(who, offering(), "postgresql")
        db = EnvironmentGeneration.objects.get(environment__uuid=ref.uuid, number=1).db_name
        prov.create(db, SCRIPT)
        names.append(db)
        Environment.objects.filter(uuid=ref.uuid).update(status=READY)
        return Ready(user, who, ref, db)

    yield make
    for name in names:
        prov.drop(name)
