from datetime import date, datetime
from uuid import UUID

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import F, Max
from django.db.models.functions import Now
from django.utils import timezone

from modules.academic_structure import commands as membership
from modules.academic_structure import queries as academic
from modules.audit import commands as audit
from modules.audit.contracts import ObjectRef
from modules.courses.access import check_aware, check_target, require_area, require_student, require_teacher
from modules.courses.codes import code_hash, new_code
from modules.courses.contracts import DeadlineScope, NewInvite, RequestDecision
from modules.courses.exceptions import Conflict, Forbidden, NotFound, ValidationError, VersionConflict
from modules.courses.models import (
    AvailabilityRule,
    CourseDefinition,
    CourseOffering,
    CourseRelease,
    CourseTeacherAssignment,
    Deadline,
    Enrollment,
    InviteCode,
    JoinRequest,
    OfferingGroup,
)
from modules.identity import commands as accounts
from modules.identity import queries as identity
from shared.errors import AppError

MAX_USES = 2**31 - 1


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


def create_invite(actor, offering, group, expires_at, max_uses):
    require_teacher(actor)
    with transaction.atomic():
        target = _get(CourseOffering.objects, offering)
        require_area(actor, target, group)
        if not target.groups.filter(group_id=group).exists():
            raise ValidationError("группа не входит в поток")
        _check_limits(expires_at, max_uses)
        code = new_code()
        row = InviteCode.objects.create(
            offering=target,
            group_id=group,
            code_hash=code_hash(code),
            expires_at=expires_at,
            max_uses=max_uses,
            created_by_id=actor.user_uuid,
        )
        data = {"offering_uuid": str(offering), "group_uuid": str(group), "max_uses": max_uses}
        data["expires_at"] = expires_at.isoformat()
        _audit(actor, "invite.created", "invite_code", row, "создание кода вступления", data)
    return NewInvite(row.uuid, code, target.uuid, group, expires_at, max_uses)


def disable_invite(actor, invite):
    """Повторное отключение ничего не меняет, зачисления сохраняются."""
    require_teacher(actor)
    with transaction.atomic():
        row = _get(InviteCode.objects.select_for_update(), invite)
        require_area(actor, row.offering_id, row.group_id)
        if row.disabled_at:
            return
        InviteCode.objects.filter(pk=row.pk).update(disabled_at=Now(), updated_at=Now(), version=F("version") + 1)
        _audit(actor, "invite.disabled", "invite_code", row, "отключение кода вступления", {})


def request_join(actor, code):
    """Заявка по коду; лимит тратят только неверные коды."""
    require_student(actor)
    wanted = [("courses.join_user", str(actor.user_uuid), settings.JOIN_FAILURE_LIMIT)]
    if actor.client_addr:
        wanted.append(("courses.join_addr", actor.client_addr, settings.JOIN_ADDR_LIMIT))
    # попытка занимается вне транзакции заявки, иначе отказ откатил бы счётчик
    attempts = accounts.reserve_attempts(actor, wanted)
    try:
        request = _join(actor, code_hash(code))
    except Conflict:
        accounts.refund_attempts(actor, attempts)
        raise
    accounts.refund_attempts(actor, attempts)
    return request


def _join(actor, digest):
    with transaction.atomic():
        # блокировка кода: последнее использование и отключение не пересекаются с заявкой
        invite = InviteCode.objects.select_for_update().filter(code_hash=digest).first() if digest else None
        if invite is None:
            raise _bad_code()
        existing = _existing(actor.user_uuid, invite.offering_id)
        if existing:
            return existing.to_ref()
        used_up = invite.max_uses is not None and invite.used_count >= invite.max_uses
        if invite.disabled_at or invite.expires_at <= timezone.now() or used_up:
            raise _bad_code()
        if invite.offering.status == CourseOffering.Status.CLOSED:
            raise Conflict("offering is closed")
        return _new_request(actor, invite).to_ref()


def _new_request(actor, invite):
    try:
        with transaction.atomic():
            row = JoinRequest.objects.create(invite_code=invite, offering=invite.offering, user_id=actor.user_uuid)
    except IntegrityError:
        # параллельная заявка по другому коду того же потока успела раньше
        existing = _existing(actor.user_uuid, invite.offering_id)
        if existing is None:
            raise
        return existing
    InviteCode.objects.filter(pk=invite.pk).update(used_count=F("used_count") + 1, updated_at=Now())
    data = {"offering_uuid": str(invite.offering.uuid), "invite_uuid": str(invite.uuid)}
    _audit(actor, "join.requested", "join_request", row, "заявка на вступление", data)
    return row


def _existing(user, offering):
    rows = JoinRequest.objects.filter(user_id=user, offering=offering).order_by("-pk")
    pending = rows.filter(status=JoinRequest.Status.PENDING).first()
    if pending or not Enrollment.objects.filter(user_id=user, offering=offering, status="active").exists():
        return pending
    return rows.filter(status=JoinRequest.Status.APPROVED).first()


def _bad_code():
    # один ответ на все случаи, чтобы по нему не угадывали существующие коды
    return ValidationError("код не подходит")


def _check_limits(expires_at, max_uses):
    aware = isinstance(expires_at, datetime) and timezone.is_aware(expires_at)
    if not aware or expires_at <= timezone.now():
        raise ValidationError("срок действия должен быть в будущем")
    if max_uses is None:
        return
    if type(max_uses) is not int or not 1 <= max_uses <= MAX_USES:
        raise ValidationError("число использований не меньше 1")


def approve_join(actor, requests):
    """Каждая заявка решается своей транзакцией, отказ по одной не отменяет остальные."""
    require_teacher(actor)
    return tuple(_decision(actor, request) for request in requests)


def reject_join(actor, request):
    require_teacher(actor)
    with transaction.atomic():
        row = _pending(actor, request)
        _decide(actor, row, JoinRequest.Status.REJECTED, "join.rejected", "отклонение заявки", {})
    return row.to_ref()


def _decision(actor, request):
    try:
        return RequestDecision(request, _approve(actor, request), None)
    except AppError as err:
        return RequestDecision(request, None, err.code)


@transaction.atomic
def _approve(actor, request):
    row = _pending(actor, request)
    if row.offering.status == CourseOffering.Status.CLOSED:
        raise Conflict("offering is closed")
    membership.add_membership(actor, row.user_id, row.invite_code.group_id)
    enrollment, _ = Enrollment.objects.get_or_create(offering=row.offering, user_id=row.user_id)
    data = {"enrollment_uuid": str(enrollment.uuid)}
    _decide(actor, row, JoinRequest.Status.APPROVED, "join.approved", "подтверждение заявки", data)
    return enrollment.uuid


def _pending(actor, request):
    """Заявка своей области под блокировкой: из двух решений проходит первое."""
    row = _get(JoinRequest.objects.select_for_update(), request)
    try:
        require_area(actor, row.offering_id, row.invite_code.group_id)
    except (Forbidden, NotFound) as err:
        raise NotFound("JoinRequest not found") from err
    if row.status != JoinRequest.Status.PENDING:
        raise Conflict("request is already decided")
    return row


def _decide(actor, row, status, action, reason, data):
    row.status, row.decided_by_id, row.decided_at = status, actor.user_uuid, timezone.now()
    row.version += 1
    row.save(update_fields=["status", "decided_by", "decided_at", "version", "updated_at"])
    _audit(actor, action, "join_request", row, reason, data)


def _require_admin(actor):
    if not (actor.is_admin and actor.mfa_passed):
        raise Forbidden("admin with MFA is required")


def set_availability(actor, offering, group, target, opens_at, closes_at, expected_version):
    """Создаёт правило или меняет по версии; без правила цель закрыта."""
    require_teacher(actor)
    with transaction.atomic():
        found = _get(CourseOffering.objects, offering)
        require_area(actor, found, group)
        if not found.groups.filter(group_id=group).exists():
            raise ValidationError("группа не входит в поток")
        _check_window(target, opens_at, closes_at)
        rules = AvailabilityRule.objects.filter(offering=found, group_id=group)
        rule = rules.select_for_update().filter(target_type=target.type, target_uuid=target.uuid).first()
        if rule is None:
            rule = _new_rule(actor, found, group, target, opens_at, closes_at, expected_version)
        else:
            if expected_version != rule.version:
                raise VersionConflict("availability rule was changed")
            rule.opens_at, rule.closes_at, rule.set_by_id = opens_at, closes_at, actor.user_uuid
            rule.version += 1
            rule.save()
        data = {"offering_uuid": str(offering), "group_uuid": str(group), "target_type": target.type}
        data |= {"target_uuid": str(target.uuid), "version": rule.version}
        data |= {"opens_at": opens_at.isoformat(), "closes_at": closes_at.isoformat()}
        _audit(actor, "availability.set", "availability_rule", rule, "изменение доступности", data)
    return rule.to_availability()


def _new_rule(actor, offering, group, target, opens_at, closes_at, expected_version):
    if expected_version is not None:
        raise VersionConflict("availability rule does not exist")
    try:
        with transaction.atomic():
            return AvailabilityRule.objects.create(
                offering=offering,
                group_id=group,
                target_type=target.type,
                target_uuid=target.uuid,
                opens_at=opens_at,
                closes_at=closes_at,
                set_by_id=actor.user_uuid,
            )
    except IntegrityError as err:
        # параллельный вызов успел создать правило раньше
        raise VersionConflict("availability rule was created concurrently") from err


def _check_window(target, opens_at, closes_at):
    check_target(target)
    check_aware(opens_at)
    check_aware(closes_at)
    if closes_at <= opens_at:
        raise ValidationError("закрытие должно быть позже открытия")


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


def set_deadline(actor, scope, assignment, due_at, cutoff_at, reason, expected_number):
    """Новая версия срока группы или личного продления; версии не меняются и не удаляются."""
    require_teacher(actor)
    _check_deadline(scope, assignment, due_at, cutoff_at, expected_number)
    reason = _reason(reason)
    with transaction.atomic():
        offering = _get(CourseOffering.objects, scope.offering)
        require_area(actor, offering, scope.group)
        if not offering.groups.filter(group_id=scope.group).exists():
            raise ValidationError("группа не входит в поток")
        key = _deadline_key(actor, offering, scope)
        versions = Deadline.objects.filter(offering=offering, assignment_uuid=assignment, **key)
        last = versions.aggregate(last=Max("number"))["last"]
        if expected_number != last:
            raise VersionConflict("deadline was changed")
        row = _new_deadline(actor, offering, key, assignment, (last or 0) + 1, due_at, cutoff_at, reason)
        data = {
            "offering_uuid": str(scope.offering),
            "group_uuid": str(scope.group),
            "assignment_uuid": str(assignment),
        }
        data |= {"number": row.number, "due_at": due_at.isoformat(), "scope": row.to_ref().scope}
        data |= {"cutoff_at": cutoff_at.isoformat() if cutoff_at else None}
        if scope.user:
            data["user_uuid"] = str(scope.user)
        _audit(actor, "deadline.set", "deadline", row, reason, data)
    return row.to_ref()


def _deadline_key(actor, offering, scope):
    if scope.user is None:
        return {"group_id": scope.group}
    enrollment = Enrollment.objects.filter(offering=offering, user_id=scope.user, status="active").first()
    if enrollment is None:
        raise NotFound("enrollment not found")
    current = academic.current_group(actor, scope.user)
    if current is None or current.uuid != scope.group:
        # зачисленный в другую группу неотличим от незнакомого студента
        raise NotFound("enrollment not found")
    return {"enrollment": enrollment}


def _new_deadline(actor, offering, key, assignment, number, due_at, cutoff_at, reason):
    try:
        with transaction.atomic():
            return Deadline.objects.create(
                offering=offering,
                assignment_uuid=assignment,
                number=number,
                due_at=due_at,
                cutoff_at=cutoff_at,
                reason=reason,
                set_by_id=actor.user_uuid,
                **key,
            )
    except IntegrityError as err:
        # параллельный вызов успел записать эту версию раньше
        raise VersionConflict("deadline was changed concurrently") from err


def _check_deadline(scope, assignment, due_at, cutoff_at, expected_number):
    if not isinstance(scope, DeadlineScope) or not isinstance(assignment, UUID):
        raise ValidationError("укажите область срока и задание")
    ids = (scope.offering, scope.group) + (() if scope.user is None else (scope.user,))
    if not all(isinstance(i, UUID) for i in ids):
        raise ValidationError("идентификаторы области срока должны быть UUID")
    check_aware(due_at)
    if cutoff_at is not None:
        check_aware(cutoff_at)
        if cutoff_at < due_at:
            raise ValidationError("крайняя дата раньше срока")
    if expected_number is not None and type(expected_number) is not int:
        raise VersionConflict("deadline number must be an integer")


def _reason(value):
    value = value.strip() if isinstance(value, str) else ""
    if not value or len(value) > 500 or not value.isprintable():
        raise ValidationError("причина: от 1 до 500 печатных знаков")
    return value
