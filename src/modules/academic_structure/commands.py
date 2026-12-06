from django.db import IntegrityError, transaction
from django.db.models import F
from django.db.models.functions import Now

from modules.academic_structure.access import require_staff, require_transfer
from modules.academic_structure.exceptions import Conflict, Forbidden, NotFound, ValidationError, VersionConflict
from modules.academic_structure.models import Group, GroupMembership, StudentTransfer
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


def transfer(actor, user, to_group, reason, expected_version):
    """Закрывает действующее членство и открывает новое в другой группе одной транзакцией."""
    require_transfer(actor)
    reason = _reason(reason)
    with transaction.atomic():
        # no_key не мешает FK-вставкам в исходную группу, иначе встречные переводы ждут друг друга
        target = Group.objects.select_for_update(no_key=True).filter(uuid=to_group).first()
        if target is None:
            raise NotFound("group not found")
        current = _locked_active(user)
        if current.group_id == target.pk:
            return current.to_membership()
        if target.closed_at:
            raise Conflict("group is closed")
        if type(expected_version) is not int or current.version != expected_version:
            raise VersionConflict("membership was changed")
        GroupMembership.objects.filter(pk=current.pk).update(ended_at=Now(), updated_at=Now(), version=F("version") + 1)
        # версия растёт по студенту: перевод по версии, прочитанной до чужого перевода, не пройдёт
        row = GroupMembership.objects.create(user_id=user, group=target, version=current.version + 1)
        record = StudentTransfer.objects.create(
            user_id=user, from_group=current.group, to_group=target, reason=reason, performed_by_id=actor.user_uuid
        )
        data = {"user_uuid": str(user), "from_group_uuid": str(current.group.uuid), "to_group_uuid": str(to_group)}
        data["reason"] = reason
        audit.record(actor, "student.transferred", ObjectRef("student_transfer", record.uuid), "перевод студента", data)
    return row.to_membership()


def _locked_active(user):
    # без of блокировалась бы и строка исходной группы, а встречные переводы ждали бы друг друга
    rows = GroupMembership.objects.select_for_update(of=("self",)).select_related("group")
    current = rows.filter(user_id=user, ended_at=None).first()
    if current is not None:
        return current
    # параллельный перевод успел закрыть членство, пока команда ждала блокировку
    if GroupMembership.objects.filter(user_id=user).exists():
        raise VersionConflict("membership was changed")
    raise NotFound("student has no group")


def _reason(value):
    value = value.strip() if isinstance(value, str) else ""
    if not value or len(value) > StudentTransfer._meta.get_field("reason").max_length or not value.isprintable():
        raise ValidationError("причина перевода: от 1 до 500 печатных знаков")
    return value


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
