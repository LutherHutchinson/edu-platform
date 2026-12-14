from io import StringIO
from uuid import UUID

import pytest
from django.core.management import CommandError, call_command
from people import PASSWORD, code, make_admin, make_user

from modules.academic_structure.models import Group
from modules.courses.models import CourseOffering, CourseTeacherAssignment
from modules.identity.models import RoleAssignment, TotpDevice

pytestmark = pytest.mark.django_db


@pytest.fixture
def run(monkeypatch):
    admin, secret = make_admin()

    def call(*args, password=PASSWORD, totp=None):
        # каждый запуск входит заново, а принятый шаг TOTP повторно не годится
        TotpDevice.objects.filter(user=admin).update(last_used_step=None)
        answers = iter([password, totp if totp is not None else code(secret)])
        monkeypatch.setattr("getpass.getpass", lambda prompt="": next(answers))
        out = StringIO()
        call_command("courses_setup", *args, "--admin-email", admin.email, stdout=out)
        return out.getvalue().strip()

    return call


def new_group(run):
    return run("group", "--code", "АГ-1", "--title", "Группа", "--year", "2026")


def new_offering(run, group):
    course = run("course", "--code", "DB", "--title", "Курс")
    release = run("release", "--course", course)
    dates = ("--starts", "2026-09-01", "--ends", "2027-06-30")
    return run("offering", "--release", release, "--title", "Поток", *dates, "--group", group)


def test_command_builds_offering_with_teacher(run):
    group, teacher = new_group(run), make_user()
    offering = new_offering(run, group)

    assignment = run("teacher", "--offering", offering, "--email", teacher.email, "--group", group)

    row = CourseTeacherAssignment.objects.get(uuid=UUID(assignment))
    assert (row.user_id, row.group_id) == (teacher.uuid, UUID(group))
    assert CourseOffering.objects.get(uuid=UUID(offering)).status == "active"
    assert RoleAssignment.objects.filter(user=teacher, role="teacher", revoked_at=None).count() == 1


def test_existing_teacher_role_is_reused(run):
    group, teacher = new_group(run), make_user()
    offering = new_offering(run, group)
    run("teacher", "--offering", offering, "--email", teacher.email, "--group", group)

    run("teacher", "--offering", offering, "--email", teacher.email)

    assert CourseTeacherAssignment.objects.filter(user_id=teacher.uuid).count() == 2
    assert RoleAssignment.objects.filter(user=teacher, role="teacher").count() == 1


def test_failed_assignment_leaves_no_role(run):
    offering, teacher = new_offering(run, new_group(run)), make_user()
    other = run("group", "--code", "АГ-2", "--title", "Другая", "--year", "2026")

    with pytest.raises(CommandError, match="validation"):
        run("teacher", "--offering", offering, "--email", teacher.email, "--group", other)

    assert not RoleAssignment.objects.filter(user=teacher).exists()


# F-CRS-06
@pytest.mark.parametrize("wrong", [{"password": "ne-tot-parol-1"}, {"totp": "000000x"}])
def test_wrong_credentials_change_nothing(run, wrong):
    with pytest.raises(CommandError, match="unauthenticated"):
        run("group", "--code", "АГ-3", "--title", "Группа", "--year", "2026", **wrong)

    assert not Group.objects.exists()


def test_user_without_admin_role_is_refused(monkeypatch):
    user = make_user()
    answers = iter([PASSWORD, ""])
    monkeypatch.setattr("getpass.getpass", lambda prompt="": next(answers))

    with pytest.raises(CommandError, match="forbidden"):
        call_command(
            "courses_setup", "group", "--admin-email", user.email, "--code", "X", "--title", "Y", "--year", "2026"
        )

    assert not Group.objects.exists()


def test_command_grants_the_content_role_once(run):
    author = make_user()

    first = run("content", "--email", author.email)
    again = run("content", "--email", author.email)

    assert first == again == str(author.uuid)
    assert RoleAssignment.objects.filter(user=author, role="content", revoked_at=None).count() == 1
