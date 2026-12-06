import pytest
from django.db import ProgrammingError, connection, transaction
from people import actor, make_user

from modules.academic_structure import commands
from modules.academic_structure.models import Group, GroupMembership

pytestmark = pytest.mark.django_db


def test_application_role_writes_but_never_deletes():
    admin, student = actor("admin"), make_user()
    with connection.cursor() as cur:
        cur.execute("SET LOCAL ROLE edu_app")

    group = commands.create_group(admin, "G-1", "Группа", 2026)
    commands.add_membership(admin, student.uuid, group.uuid)

    for model in (GroupMembership, Group):
        # напрямую в SQL: ORM отказала бы по PROTECT раньше, чем PostgreSQL по правам
        with pytest.raises(ProgrammingError, match="permission denied"), transaction.atomic():
            with connection.cursor() as cur:
                cur.execute(f"DELETE FROM {model._meta.db_table}")
