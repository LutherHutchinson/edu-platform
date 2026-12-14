from uuid import UUID

from django.db.models import Q

from modules.academic_structure import queries as academic
from modules.courses.access import area, check_aware, check_target, require_area, require_student, require_teacher
from modules.courses.contracts import (
    CourseSchedule,
    InviteSummary,
    MyRequest,
    PendingRequest,
    StudentOffering,
    Target,
    TargetSchedule,
    TeachingOffering,
)
from modules.courses.exceptions import Forbidden, NotFound, ValidationError
from modules.courses.models import (
    AvailabilityRule,
    CourseDefinition,
    CourseOffering,
    CourseTeacherAssignment,
    Deadline,
    Enrollment,
    InviteCode,
    JoinRequest,
)
from modules.identity import queries as identity


def teaching_offerings(actor):
    require_teacher(actor)
    mine = CourseTeacherAssignment.objects.filter(user_id=actor.user_uuid, ended_at=None).values("offering_id")
    return tuple(_teaching(actor, o) for o in CourseOffering.objects.filter(pk__in=mine).order_by("pk"))


def offering_invites(actor, offering):
    rows = _in_area(actor, offering, InviteCode.objects, "group_id").order_by("pk")
    return tuple(InviteSummary(r.uuid, r.group_id, r.expires_at, r.max_uses, r.used_count, r.disabled_at) for r in rows)


def pending_requests(actor, offering):
    rows = _in_area(actor, offering, JoinRequest.objects, "invite_code__group_id")
    rows = list(rows.filter(status=JoinRequest.Status.PENDING).select_related("invite_code").order_by("pk"))
    cards = {c.uuid: c for c in identity.get_users(actor, [r.user_id for r in rows])}
    return tuple(
        PendingRequest(
            r.uuid, r.user_id, cards[r.user_id].full_name, cards[r.user_id].email, r.invite_code.group_id, r.created_at
        )
        for r in rows
    )


def my_requests(actor):
    require_student(actor)
    rows = JoinRequest.objects.filter(user_id=actor.user_uuid).select_related("offering", "invite_code")
    enrolled = dict(Enrollment.objects.filter(user_id=actor.user_uuid).values_list("offering_id", "status"))
    return tuple(
        MyRequest(
            r.uuid,
            r.offering.title,
            r.invite_code.group_id,
            str(r.status),
            enrolled.get(r.offering_id) if r.status == JoinRequest.Status.APPROVED else None,
        )
        for r in rows.order_by("-pk")
    )


def my_offerings(actor):
    require_student(actor)
    return tuple(_student_offering(o) for o in _enrolled(actor).order_by("starts_on", "pk"))


def offering_schedule(actor, offering):
    """Все цели текущей группы с окнами доступа; чужой поток неотличим от несуществующего."""
    require_student(actor)
    if not isinstance(offering, UUID):
        raise ValidationError("поток должен быть UUID")
    found = _enrolled(actor).filter(uuid=offering).first()
    if found is None:
        raise NotFound("not found")
    group = academic.current_group(actor, actor.user_uuid)
    rules = AvailabilityRule.objects.filter(offering=found).order_by("opens_at", "pk")
    rules = rules.filter(group_id=group.uuid) if group else rules.none()
    targets = tuple(TargetSchedule(Target(r.target_type, r.target_uuid), r.opens_at, r.closes_at) for r in rules)
    return CourseSchedule(_student_offering(found), targets)


def _enrolled(actor):
    mine = Enrollment.objects.filter(user_id=actor.user_uuid, status="active").values("offering_id")
    return CourseOffering.objects.filter(pk__in=mine).select_related("release__course")


def _student_offering(row):
    course = row.release.course
    return StudentOffering(row.uuid, row.title, course.uuid, course.title, row.starts_on, row.ends_on)


def teaches(actor, user, offering=None):
    """Входит ли студент в область преподавателя по зачислению и текущей группе; offering сужает до одного потока."""
    require_teacher(actor)
    enrolled = Enrollment.objects.filter(user_id=user, status="active")
    if offering is not None:
        enrolled = enrolled.filter(offering__uuid=offering)
    enrolled = enrolled.values("offering_id")
    mine = CourseTeacherAssignment.objects.filter(user_id=actor.user_uuid, ended_at=None, offering_id__in=enrolled)
    if mine.filter(group__isnull=True).exists():
        return True
    group = academic.current_group(actor, user)
    return group is not None and mine.filter(group_id=group.uuid).exists()


def reviewed_students(actor, offering):
    """UUID студентов потока в области преподавателя: то же правило, что у teaches, одной выборкой."""
    require_teacher(actor)
    target = CourseOffering.objects.filter(uuid=offering).first()
    if target is None:
        raise NotFound("offering not found")
    groups = area(actor, target)
    enrolled = Enrollment.objects.filter(offering=target, status="active")
    if groups is not None:
        enrolled = enrolled.filter(user_id__in=academic.current_students(actor, groups))
    return tuple(enrolled.values_list("user_id", flat=True))


def check_access(actor, user, offering, target, at):
    """Один not_found на любой отказ, чтобы по ответу нельзя было узнать причину."""
    if actor.user_uuid is None or actor.user_uuid != user:
        raise Forbidden("access is checked for the signed-in user only")
    if not isinstance(offering, UUID):
        raise ValidationError("поток должен быть UUID")
    check_target(target)
    check_aware(at)
    group = academic.current_group(actor, user)
    enrolled = Enrollment.objects.filter(offering__uuid=offering, user_id=user, status="active").exists()
    open_now = (
        group is not None
        and AvailabilityRule.objects.filter(
            offering__uuid=offering,
            group_id=group.uuid,
            target_type=target.type,
            target_uuid=target.uuid,
            opens_at__lte=at,
            closes_at__gt=at,
        ).exists()
    )
    if not (enrolled and open_now):
        raise NotFound("not found")


def _teaching(actor, offering):
    groups = area(actor, offering)
    if groups is None:
        groups = offering.groups.values_list("group_id", flat=True)
    refs = academic.get_groups(actor, list(groups))
    return TeachingOffering(offering.uuid, offering.title, str(offering.status), refs)


def _in_area(actor, offering, manager, group_field):
    """Строки потока, ограниченные группами преподавателя."""
    require_teacher(actor)
    target = CourseOffering.objects.filter(uuid=offering).first()
    if target is None:
        raise NotFound("offering not found")
    groups = area(actor, target)
    rows = manager.filter(offering=target)
    return rows if groups is None else rows.filter(**{f"{group_field}__in": groups})


def effective_deadline(actor, user, offering, assignment):
    """Срок студента: последняя личная версия, иначе последняя версия его текущей группы; без зачисления None."""
    if actor.user_uuid is None or actor.user_uuid != user:
        raise Forbidden("deadlines are read for the signed-in user only")
    if not isinstance(assignment, UUID) or not isinstance(offering, UUID):
        raise ValidationError("укажите поток и задание")
    enrollment = Enrollment.objects.filter(offering__uuid=offering, user_id=user, status="active").first()
    if enrollment is None:
        return None
    rows = Deadline.objects.filter(offering=enrollment.offering, assignment_uuid=assignment).order_by("-number")
    found = rows.filter(enrollment=enrollment).first()
    if found is None:
        group = academic.current_group(actor, user)
        found = rows.filter(group_id=group.uuid).first() if group else None
    return found.to_ref() if found else None


def effective_deadlines(actor, user, offering, assignments):
    """{assignment: DeadlineRef} по правилу effective_deadline, одним запросом на весь список."""
    if actor.user_uuid is None or actor.user_uuid != user:
        raise Forbidden("deadlines are read for the signed-in user only")
    if not isinstance(offering, UUID) or not all(isinstance(a, UUID) for a in assignments):
        raise ValidationError("укажите поток и задания")
    enrollment = Enrollment.objects.filter(offering__uuid=offering, user_id=user, status="active").first()
    if enrollment is None:
        return {}
    group = academic.current_group(actor, user)
    mine = Q(enrollment=enrollment)
    if group:
        mine |= Q(group_id=group.uuid)
    rows = Deadline.objects.filter(mine, offering_id=enrollment.offering_id, assignment_uuid__in=assignments)
    found = {}
    # личный срок важнее группового, среди версий последняя
    for row in sorted(rows, key=lambda r: (r.enrollment_id is None, -r.number)):
        found.setdefault(row.assignment_uuid, row.to_ref())
    return found


def enrollment_of(actor, user, offering):
    """Uuid активного зачисления студента в потоке, None без него; только для самого студента."""
    if actor.user_uuid is None or actor.user_uuid != user:
        raise Forbidden("enrollments are read for the signed-in user only")
    if not isinstance(offering, UUID):
        raise ValidationError("укажите поток")
    found = Enrollment.objects.filter(offering__uuid=offering, user_id=user, status="active").first()
    return found.uuid if found else None


def get_course(actor, course):
    """Курс для публикации заданий; доступно ролям content и admin с MFA."""
    if not (actor.mfa_passed and (actor.has_role("content") or actor.has_role("admin"))):
        raise Forbidden("content or admin role with MFA is required")
    found = CourseDefinition.objects.filter(uuid=course).first()
    if found is None:
        raise NotFound("course not found")
    return found.to_ref()


def list_courses(actor):
    if not (actor.mfa_passed and (actor.has_role("content") or actor.has_role("admin"))):
        raise Forbidden("content or admin role with MFA is required")
    return [row.to_ref() for row in CourseDefinition.objects.order_by("code")]


def offering_content_rules(actor, offering, group):
    """({(тип, uuid): Availability}, {задание: DeadlineRef}) группы потока; личные продления не входят."""
    require_teacher(actor)
    target = CourseOffering.objects.filter(uuid=offering).first()
    if target is None:
        raise NotFound("offering not found")
    require_area(actor, target, group)
    if not target.groups.filter(group_id=group).exists():
        raise NotFound("group not found")
    rules = AvailabilityRule.objects.filter(offering=target, group_id=group)
    deadlines = Deadline.objects.filter(offering=target, group_id=group).order_by("number")
    return (
        {(row.target_type, row.target_uuid): row.to_availability() for row in rules},
        {row.assignment_uuid: row.to_ref() for row in deadlines},
    )


def offering_course(actor, offering):
    """Курс потока для преподавателя всего потока; преподаватель одной группы получает forbidden."""
    require_teacher(actor)
    target = CourseOffering.objects.select_related("release__course").filter(uuid=offering).first()
    if target is None:
        raise NotFound("offering not found")
    if area(actor, target) is not None:
        raise Forbidden("the action needs a teacher of the whole offering")
    return target.release.course.uuid


def course_of(actor, offering):
    """Курс потока для зачисленного студента и преподавателя потока; остальным один not_found."""
    if actor.user_uuid is None:
        raise Forbidden("sign in first")
    if not isinstance(offering, UUID):
        raise ValidationError("поток должен быть UUID")
    found = CourseOffering.objects.select_related("release__course").filter(uuid=offering).first()
    enrolled = found and Enrollment.objects.filter(offering=found, user_id=actor.user_uuid, status="active").exists()
    teaching = (
        found
        and CourseTeacherAssignment.objects.filter(offering=found, user_id=actor.user_uuid, ended_at=None).exists()
    )
    if not (enrolled or teaching):
        raise NotFound("not found")
    return found.release.course.uuid
