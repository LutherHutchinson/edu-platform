from uuid import UUID

from django.db.models import F
from django.utils import timezone

from modules.assignments import submit
from modules.assignments.access import require_content
from modules.assignments.contracts import (
    IN_PROGRESS,
    SERVICE,
    AssignmentItem,
    AttemptSubmission,
    AttemptView,
    DraftRef,
    GradingTerms,
    ReviewItem,
    ReviewPage,
    StatementRef,
    VersionSource,
)
from modules.assignments.exceptions import Conflict, Forbidden, NotFound, ValidationError
from modules.assignments.models import (
    Assignment,
    AssignmentSeries,
    AssignmentVersion,
    Attempt,
    LatePolicyVersion,
    Submission,
)
from modules.courses import queries as courses
from modules.courses.contracts import Target
from modules.courses.exceptions import NotFound as CourseNotFound
from shared.headings import heading

REVIEW_PAGE = 50
MAX_PAGE = 10_000


def get_submission(actor, submission):
    """Отправка для владельца и преподавателя области; остальным тот же отказ, что и для неизвестной."""
    row = _row(submission)
    if actor.user_uuid is None or (not _owns(actor, row) and not _reviews(actor, row)):
        raise NotFound("submission not found")
    return row.to_ref()


def late_run_risk(actor, attempt):
    """Что изменит запуск SQL: None, отправка станет поздней или станет невозможной."""
    row = Attempt.objects.filter(uuid=attempt, user_id=actor.user_uuid).first()
    if row is None or actor.user_uuid is None:
        raise NotFound("attempt not found")
    # повторная отправка могла успеть раньше, тогда менять базу уже нельзя
    if row.status != IN_PROGRESS:
        raise Conflict("attempt does not accept answers")
    now = timezone.now()
    rows = submit.database_attempts(row)
    submit.require_no_late_submission(actor, rows, now)
    return submit.worst_risk(actor, rows, now)


def series_snapshot(actor, attempt):
    """Снимок последней принятой отправки серии с этой базой; None вне серии и пока отправок нет."""
    mine = Attempt.objects.select_related("assignment").filter(uuid=attempt, user_id=actor.user_uuid)
    row = mine.first()
    if row is None or actor.user_uuid is None:
        raise NotFound("attempt not found")
    if row.assignment.series_id is None:
        return None
    return _last_snapshot(Submission.objects.filter(attempt__user_id=row.user_id), row.environment_id)


def _last_snapshot(sent, environment):
    last = sent.filter(attempt__environment_id=environment).order_by("-accepted_at", "-id").first()
    return _snapshot_of(last) if last else None


def review_queue(actor, offering, assignment=None, page=1):
    """Отправки потока от студентов области преподавателя, новые сверху."""
    if type(page) is not int or not 1 <= page <= MAX_PAGE:
        raise ValidationError("page: целое число от 1")
    students = courses.reviewed_students(actor, offering)
    rows = Submission.objects.filter(attempt__offering_id=offering, attempt__user_id__in=students)
    if assignment is not None:
        rows = rows.filter(attempt__assignment__uuid=assignment)
    start = (page - 1) * REVIEW_PAGE
    rows = rows.select_related("attempt__assignment").order_by("-accepted_at", "-id")[start : start + REVIEW_PAGE + 1]
    found = list(rows)
    items = tuple(_review_item(s) for s in found[:REVIEW_PAGE])
    return ReviewPage(items, page, len(found) > REVIEW_PAGE)


def review_assignments(actor, offering):
    """Задания, по которым есть отправки студентов области; для фильтра списка."""
    students = courses.reviewed_students(actor, offering)
    rows = Submission.objects.filter(attempt__offering_id=offering, attempt__user_id__in=students)
    return tuple(rows.values_list("attempt__assignment__uuid", flat=True).distinct())


def reviewable(actor, submissions):
    """Подмножество отправок из области преподавателя; правило то же, что у can_review, но одним проходом."""
    rows = Submission.objects.filter(uuid__in=submissions).values_list(
        "uuid", "attempt__offering_id", "attempt__user_id"
    )
    areas, found = {}, set()
    for uuid, offering, student in rows:
        if offering not in areas:
            areas[offering] = _area(actor, offering)
        if student in areas[offering]:
            found.add(uuid)
    return found


def _area(actor, offering):
    try:
        return set(courses.reviewed_students(actor, offering))
    except (Forbidden, CourseNotFound):
        return set()


def review_item(actor, offering, submission):
    """Одна строка списка; чужая, другого потока и неизвестная дают один not_found."""
    students = courses.reviewed_students(actor, offering)
    row = (
        Submission.objects.select_related("attempt__assignment")
        .filter(uuid=submission, attempt__offering_id=offering, attempt__user_id__in=students)
        .first()
    )
    if row is None:
        raise NotFound("submission not found")
    return _review_item(row)


def _review_item(row):
    return ReviewItem(row.uuid, row.attempt.user_id, row.attempt.assignment.uuid, row.accepted_at, row.is_late)


def can_review(actor, submission):
    """Входит ли отправка в область преподавателя; владелец и гость получают False."""
    return _reviews(actor, _row(submission))


def _row(submission):
    row = (
        Submission.objects.select_related(
            "attempt", "attempt__assignment", "attempt__assignment_version", "late_policy__assignment"
        )
        .filter(uuid=submission)
        .first()
    )
    if row is None:
        raise NotFound("submission not found")
    return row


def _reviews(actor, row):
    if actor.user_uuid is None:
        return False
    try:
        return courses.teaches(actor, row.attempt.user_id, row.attempt.offering_id)
    except Forbidden:
        return False


def get_version(actor, assignment_version):
    """Версия задания для роли content с MFA и сервисной роли."""
    if not _is_service(actor):
        require_content(actor)
    row = AssignmentVersion.objects.select_related("assignment").filter(uuid=assignment_version).first()
    if row is None:
        raise NotFound("assignment version not found")
    return row.to_ref()


def get_statement(actor, offering, assignment):
    """Условие текущей версии, пока задание открыто студенту."""
    course = _student_course(actor, offering)
    try:
        courses.check_access(actor, actor.user_uuid, offering, Target("assignment", assignment), timezone.now())
    except CourseNotFound:
        raise NotFound("not found") from None
    version = AssignmentVersion.objects.select_related("assignment").filter(
        assignment__uuid=assignment, assignment__course__uuid=course, number=F("assignment__current_version")
    )
    version = version.first()
    if version is None:
        raise NotFound("not found")
    return _statement(version)


def get_attempt(actor, offering, assignment):
    """Последняя своя попытка с черновиками или None; закрытое задание остаётся видно."""
    _student_course(actor, offering)
    mine = Attempt.objects.select_related("assignment", "assignment_version__assignment")
    row = mine.filter(user_id=actor.user_uuid, offering_id=offering, assignment__uuid=assignment)
    row = row.order_by("-number").first()
    if row is None:
        return None
    drafts = {a.slot: DraftRef(a.slot, a.content, a.revision, a.updated_at) for a in row.answers.all()}
    return AttemptView(row.to_ref(), _statement(row.assignment_version), drafts)


def get_attempt_submission(actor, attempt):
    """Идентификатор отправки и признак сбоя для владельца попытки."""
    if actor.user_uuid is None:
        raise Forbidden("sign in first")
    row = Attempt.objects.select_related("submission").filter(uuid=attempt, user_id=actor.user_uuid).first()
    if row is None:
        raise NotFound("attempt not found")
    submission = row.submission.uuid if hasattr(row, "submission") else None
    return AttemptSubmission(submission, row.status == IN_PROGRESS and row.submit_operation is not None)


def _student_course(actor, offering):
    if actor.user_uuid is None:
        raise Forbidden("sign in first")
    try:
        return courses.course_of(actor, offering)
    except CourseNotFound:
        raise NotFound("not found") from None


def _statement(version):
    return StatementRef(
        version.assignment.uuid,
        version.number,
        version.statement,
        version.engine,
        version.engine_version,
        version.max_attempts,
    )


def list_series(actor, course):
    require_content(actor)
    courses.get_course(actor, course)
    rows = AssignmentSeries.objects.filter(course__uuid=course).order_by("created_at", "id")
    return tuple(row.to_ref() for row in rows)


def list_assignments(actor, course):
    """Все задания курса для автора, в том числе без версии."""
    require_content(actor)
    courses.get_course(actor, course)
    texts = AssignmentVersion.objects.filter(assignment__course__uuid=course, number=F("assignment__current_version"))
    texts = dict(texts.values_list("assignment__uuid", "statement"))
    rows = Assignment.objects.filter(course__uuid=course).select_related("series")
    rows = rows.order_by("series__created_at", "series_position", "created_at", "id")
    return tuple(
        AssignmentItem(
            row.uuid,
            row.slug,
            row.kind,
            heading(texts.get(row.uuid, ""), row.slug),
            row.series.title if row.series_id else "",
            row.series_position,
            row.current_version,
        )
        for row in rows
    )


def version_source(actor, assignment):
    require_content(actor)
    row = Assignment.objects.filter(uuid=assignment).first()
    if row is None:
        raise NotFound("assignment not found")
    version = row.versions.filter(number=row.current_version).first()
    head = (row.uuid, row.course_id, row.slug, row.kind)
    if version is None:
        return VersionSource(*head, None, 0, "", None, None, None)
    return VersionSource(
        *head,
        version.uuid,
        version.number,
        version.statement,
        version.environment_template_id,
        version.max_score,
        version.max_attempts,
    )


def late_policies(actor, offering):
    """{задание: LatePolicyRef} действующих политик потока; как и изменять, читает преподаватель всего потока."""
    courses.offering_course(actor, offering)
    rows = LatePolicyVersion.objects.filter(offering_id=offering).select_related("assignment").order_by("number")
    return {row.assignment.uuid: row.to_ref() for row in rows}


def assignment_titles(actor, course, uuids=None):
    """{uuid: название} опубликованных заданий курса (без uuids всех); доступ проверяет workflow."""
    if actor.user_uuid is None:
        raise Forbidden("sign in first")
    rows = AssignmentVersion.objects.filter(assignment__course__uuid=course, number=F("assignment__current_version"))
    if uuids is not None:
        rows = rows.filter(assignment__uuid__in=uuids)
    rows = rows.values_list("assignment__uuid", "statement", "assignment__slug")
    return {uuid: heading(statement, slug) for uuid, statement, slug in rows}


def get_grading_terms(actor, submission):
    """Условия оценки отправки владельцу, преподавателю области и сервису; остальным отказ как для неизвестной."""
    row = _row(submission)
    if not _is_service(actor) and not _owns(actor, row) and not _reviews(actor, row):
        raise NotFound("submission not found")
    attempt = row.attempt
    policy = row.late_policy.to_ref() if row.late_policy else None
    return GradingTerms(
        row.uuid,
        attempt.assignment.uuid,
        attempt.assignment_version.uuid,
        attempt.assignment_version.max_score,
        row.accepted_at,
        row.due_at,
        policy,
        row.enrollment,
        attempt.user_id,
        _snapshot_of(row),
        row.engine,
        row.engine_version,
    )


def _is_service(actor):
    return actor.user_uuid is None and actor.has_role(SERVICE)


def _owns(actor, row):
    return actor.user_uuid is not None and actor.user_uuid == row.attempt.user_id


def _snapshot_of(row):
    art = row.artifacts.filter(kind="db_snapshot").first()
    return UUID(art.manifest_entry["snapshot"]) if art else None
