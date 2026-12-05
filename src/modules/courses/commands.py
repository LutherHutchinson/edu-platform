from datetime import date, datetime

from django.db import IntegrityError, transaction
from django.db.models import Max

from modules.academic_structure import queries as academic
from modules.audit import commands as audit
from modules.audit.contracts import ObjectRef
from modules.courses.exceptions import Conflict, Forbidden, NotFound, ValidationError
from modules.courses.models import (
    CourseDefinition,
    CourseOffering,
    CourseRelease,
    CourseTeacherAssignment,
    OfferingGroup,
)
from modules.identity import queries as identity


def create_course(actor, code, title):
    _require_admin(actor)
    code, title = _text("code", code), _text("title", title)
    with transaction.atomic():
        try:
            with transaction.atomic():
                course = CourseDefinition.objects.create(code=code, title=title)
        except IntegrityError as err:
            raise Conflict("course code is taken") from err
        _audit(actor, "course.created", "course", course, "создание курса", {"course_code": code})
    return course.to_ref()


def create_release(actor, course):
    _require_admin(actor)
    with transaction.atomic():
        # блокировка курса не даёт двум запросам взять один номер
        parent = _get(CourseDefinition.objects.select_for_update(), course)
        number = (parent.releases.aggregate(last=Max("number"))["last"] or 0) + 1
        release = CourseRelease.objects.create(course=parent, number=number)
        data = {"course_uuid": str(parent.uuid), "number": number}
        _audit(actor, "course_release.created", "course_release", release, "создание релиза", data)
    return release.to_ref()


def create_offering(actor, release, title, starts_on, ends_on, groups):
    """Поток сразу действующий: черновики и публикация вне WORK-M1A-006."""
    _require_admin(actor)
    title = _text("title", title)
    _check_dates(starts_on, ends_on)
    groups = list(dict.fromkeys(groups))
    if not groups:
        raise ValidationError("укажите хотя бы одну группу")
    if len(academic.get_groups(actor, groups)) != len(groups):
        raise NotFound("group not found")
    with transaction.atomic():
        offering = CourseOffering.objects.create(
            release=_get(CourseRelease.objects, release),
            title=title,
            starts_on=starts_on,
            ends_on=ends_on,
            status=CourseOffering.Status.ACTIVE,
        )
        OfferingGroup.objects.bulk_create(OfferingGroup(offering=offering, group_id=g) for g in groups)
        data = {"release_uuid": str(release), "group_uuids": [str(g) for g in groups]}
        _audit(actor, "course_offering.created", "course_offering", offering, "создание потока", data)
    return offering.to_ref()


def assign_teacher(actor, offering, user, group):
    """Только область преподавателя; роль teacher выдаёт identity."""
    _require_admin(actor)
    if not identity.get_users(actor, [user]):
        raise NotFound("user not found")
    with transaction.atomic():
        target = _get(CourseOffering.objects, offering)
        if group is not None and not target.groups.filter(group_id=group).exists():
            raise ValidationError("группа не входит в поток")
        try:
            with transaction.atomic():
                row = CourseTeacherAssignment.objects.create(offering=target, user_id=user, group_id=group)
        except IntegrityError as err:
            raise Conflict("teacher is already assigned") from err
        data = {"offering_uuid": str(offering), "user_uuid": str(user), "group_uuid": str(group) if group else None}
        _audit(actor, "teacher.assigned", "course_teacher_assignment", row, "назначение преподавателя", data)
    return row.to_assignment()


def _require_admin(actor):
    if not (actor.is_admin and actor.mfa_passed):
        raise Forbidden("admin with MFA is required")


def _get(rows, uuid):
    row = rows.filter(uuid=uuid).first()
    if row is None:
        raise NotFound(f"{rows.model.__name__} not found")
    return row


def _text(name, value):
    value = value.strip() if isinstance(value, str) else ""
    limit = CourseDefinition._meta.get_field(name).max_length
    if not value or len(value) > limit or not value.isprintable():
        raise ValidationError(f"{name}: от 1 до {limit} печатных знаков")
    return value


def _check_dates(starts_on, ends_on):
    # datetime наследует date, но даты потока без времени
    if not all(isinstance(d, date) and not isinstance(d, datetime) for d in (starts_on, ends_on)):
        raise ValidationError("укажите даты начала и конца потока")
    if ends_on < starts_on:
        raise ValidationError("поток заканчивается раньше начала")


def _audit(actor, action, kind, row, reason, data):
    audit.record(actor, action, ObjectRef(kind, row.uuid), reason, data)
