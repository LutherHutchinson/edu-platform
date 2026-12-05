from django.db import IntegrityError, transaction

from modules.academic_structure.access import require_staff
from modules.academic_structure.exceptions import Conflict, Forbidden, NotFound, ValidationError
from modules.academic_structure.models import Group, GroupMembership
from modules.audit import commands as audit
from modules.audit.contracts import ObjectRef
from modules.identity import queries as identity

# отсекает опечатки в годе набора
YEARS = range(1990, 2101)


def create_group(actor, code, title, admission_year):
    if not (actor.is_admin and actor.mfa_passed):
        raise Forbidden("admin with MFA is required")
    code, title = _text("code", code), _text("title", title)
    if not isinstance(admission_year, int) or admission_year not in YEARS:
        raise ValidationError("неверный год набора")
    with transaction.atomic():
        try:
            with transaction.atomic():
                group = Group.objects.create(code=code, title=title, admission_year=admission_year)
        except IntegrityError as err:
            raise Conflict("group code is taken") from err
        data = {"group_code": code, "admission_year": admission_year}
        audit.record(actor, "group.created", ObjectRef("group", group.uuid), "создание группы", data)
    return group.to_ref()


def add_membership(actor, user, group):
    """Первое членство студента; повтор для той же группы возвращает действующее."""
    require_staff(actor)
    if not identity.get_users(actor, [user]):
        raise NotFound("user not found")
    with transaction.atomic():
        # блокировка не даёт закрыть группу, пока в неё добавляют
        target = Group.objects.select_for_update().filter(uuid=group).first()
        if target is None:
            raise NotFound("group not found")
        if target.closed_at:
            raise Conflict("group is closed")
        current = _active(user)
        if current is None:
            return _join(actor, user, target)
    if current.group_id != target.pk:
        raise Conflict("student belongs to another group")
    return current.to_membership()


def _join(actor, user, group):
    try:
        with transaction.atomic():
            row = GroupMembership.objects.create(user_id=user, group=group)
    except IntegrityError as err:
        # параллельный запрос успел раньше, и это всегда другая группа: свою держит блокировка
        raise Conflict("student belongs to another group") from err
    data = {"user_uuid": str(user), "group_uuid": str(group.uuid)}
    audit.record(actor, "membership.added", ObjectRef("group_membership", row.uuid), "вступление в группу", data)
    return row.to_membership()


def _active(user):
    return GroupMembership.objects.select_related("group").filter(user_id=user, ended_at=None).first()


def _text(name, value):
    value = value.strip() if isinstance(value, str) else ""
    limit = Group._meta.get_field(name).max_length
    if not value or len(value) > limit or not value.isprintable():
        raise ValidationError(f"{name}: от 1 до {limit} печатных знаков")
    return value
