from modules.academic_structure.access import require_registrar, require_staff
from modules.academic_structure.exceptions import Forbidden
from modules.academic_structure.models import Group, GroupMembership, StudentTransfer


def current_group(actor, user):
    """Группа действующего членства или None; видна самому студенту и сотруднику."""
    if actor.user_uuid is None or actor.user_uuid != user:
        require_staff(actor)
    row = GroupMembership.objects.select_related("group").filter(user_id=user, ended_at=None).first()
    return row.group.to_ref() if row else None


def current_students(actor, groups):
    """UUID студентов с действующим членством в этих группах; область проверяет вызывающий."""
    require_staff(actor)
    rows = GroupMembership.objects.filter(group__uuid__in=groups, ended_at=None)
    return tuple(rows.values_list("user_id", flat=True))


def get_groups(actor, groups):
    if actor.user_uuid is None:
        raise Forbidden("sign in to read groups")
    return tuple(g.to_ref() for g in Group.objects.filter(uuid__in=groups).order_by("pk"))


def current_membership(actor, user):
    """Действующее членство с версией, нужной для перевода, или None."""
    require_registrar(actor)
    row = GroupMembership.objects.select_related("group").filter(user_id=user, ended_at=None).first()
    return row.to_membership() if row else None


def transfer_history(actor, user):
    """Область преподавателя здесь не проверяется: её проверяет вызывающий workflow."""
    require_registrar(actor)
    rows = StudentTransfer.objects.select_related("from_group", "to_group").filter(user_id=user).order_by("pk")
    return tuple(r.to_record() for r in rows)
