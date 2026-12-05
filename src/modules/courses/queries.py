from modules.academic_structure import queries as academic
from modules.courses.access import area, require_student, require_teacher
from modules.courses.contracts import InviteSummary, MyRequest, PendingRequest, TeachingOffering
from modules.courses.exceptions import NotFound
from modules.courses.models import CourseOffering, CourseTeacherAssignment, Enrollment, InviteCode, JoinRequest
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
