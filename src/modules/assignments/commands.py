import re
from decimal import Decimal
from uuid import UUID

from django.db import IntegrityError, transaction
from django.db.models import Max

from modules.assignments.access import require_content
from modules.assignments.contracts import CAP, DEDUCTION, KINDS, LATE_MODES, MANUAL
from modules.assignments.exceptions import Conflict, NotFound, ValidationError, VersionConflict
from modules.assignments.models import Assignment, AssignmentSeries, AssignmentVersion, LatePolicyVersion
from modules.audit import commands as audit
from modules.audit.contracts import ASSIGNMENT, LATE_POLICY, ObjectRef
from modules.courses import queries as courses
from modules.environments import queries as environments

SLUG = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")
TITLE_LIMIT = 200
STATEMENT_LIMIT = 100_000
MAX_SCORE = Decimal("10000")
MAX_ATTEMPTS = 1000


def create_series(actor, course, title):
    require_content(actor)
    _uuid(course)
    title = _text("title", title, TITLE_LIMIT)
    with transaction.atomic():
        courses.get_course(actor, course)
        series = AssignmentSeries.objects.create(course_id=course, title=title)
    return series.to_ref()


def create_assignment(actor, course, series, series_position, slug, kind):
    require_content(actor)
    _uuid(course)
    _check_assignment(series, series_position, slug, kind)
    with transaction.atomic():
        courses.get_course(actor, course)
        owner = _series(course, series)
        try:
            with transaction.atomic():
                row = Assignment.objects.create(
                    course_id=course, series=owner, series_position=series_position, slug=slug, kind=kind
                )
        except IntegrityError as err:
            raise Conflict("slug or series position is taken") from err
    return row.to_ref()


def publish_version(actor, assignment, statement, engine, template, max_score, max_attempts):
    """Новая неизменяемая версия; движок и его версия берутся из шаблона."""
    require_content(actor)
    _uuid(assignment)
    _uuid(template)
    statement = _text("statement", statement, STATEMENT_LIMIT, printable=False)
    max_score = _score(max_score)
    _attempts(max_attempts)
    with transaction.atomic():
        row = Assignment.objects.select_for_update().filter(uuid=assignment).first()
        if row is None:
            raise NotFound("assignment not found")
        tpl = environments.get_template(actor, template)
        if engine != tpl.engine:
            raise ValidationError("движок не совпадает с шаблоном")
        number = (row.current_version or 0) + 1
        version = AssignmentVersion.objects.create(
            assignment=row,
            number=number,
            statement=statement,
            engine=tpl.engine,
            engine_version=tpl.engine_version,
            environment_template_id=tpl.uuid,
            max_score=max_score,
            max_attempts=max_attempts,
        )
        row.current_version = number
        row.save(update_fields=["current_version", "updated_at"])
        data = {"assignment_uuid": str(assignment), "course_uuid": str(row.course_id), "number": number}
        data |= {"engine": tpl.engine, "engine_version": tpl.engine_version, "max_score": str(max_score)}
        data |= {"max_attempts": max_attempts, "template_uuid": str(tpl.uuid)}
        audit.record(
            actor, "assignment.version_published", ObjectRef(ASSIGNMENT, assignment), "публикация версии", data
        )
    return version.to_ref()


def _series(course, series):
    if series is None:
        return None
    found = AssignmentSeries.objects.filter(uuid=_uuid(series), course_id=course).first()
    if found is None:
        raise NotFound("series not found")
    return found


def _check_assignment(series, position, slug, kind):
    if (series is None) != (position is None):
        raise ValidationError("серия и позиция в серии указываются вместе")
    if position is not None and (type(position) is not int or position < 1):
        raise ValidationError("позиция в серии: целое число от 1")
    if not isinstance(slug, str) or not SLUG.fullmatch(slug):
        raise ValidationError("slug: строчные латинские буквы, цифры и дефис, до 63 знаков")
    if kind not in KINDS:
        raise ValidationError("неизвестный вид задания")


def _score(value):
    if isinstance(value, bool) or not isinstance(value, int | Decimal):
        raise ValidationError("максимальный балл: число")
    value = Decimal(value)
    if not value.is_finite() or not 0 < value <= MAX_SCORE or value != value.quantize(Decimal("0.01")):
        raise ValidationError("максимальный балл: от 0,01 до 10000 с двумя знаками")
    return value


def _attempts(value):
    if type(value) is not int or not 1 <= value <= MAX_ATTEMPTS:
        raise ValidationError("число попыток: от 1 до 1000")


def _text(name, value, limit, printable=True):
    value = value.strip() if isinstance(value, str) else ""
    if not value or len(value) > limit or "\x00" in value or (printable and not value.isprintable()):
        raise ValidationError(f"{name}: от 1 до {limit} знаков")
    return value


def _uuid(value):
    if not isinstance(value, UUID):
        raise ValidationError("идентификатор должен быть UUID")
    return value


def set_late_policy(actor, offering, assignment, mode, params, expected_number):
    """Новая версия политики опоздания потока; прежние версии не меняются."""
    _uuid(offering)
    _uuid(assignment)
    with transaction.atomic():
        course = courses.offering_course(actor, offering)
        values = _late_params(mode, params)
        _check_number(expected_number)
        row = Assignment.objects.filter(uuid=assignment, course_id=course).first()
        if row is None:
            raise NotFound("assignment not found")
        versions = LatePolicyVersion.objects.filter(offering_id=offering, assignment=row)
        last = versions.aggregate(last=Max("number"))["last"]
        if expected_number != last:
            raise VersionConflict("late policy was changed")
        try:
            with transaction.atomic():
                version = LatePolicyVersion.objects.create(
                    offering_id=offering,
                    assignment=row,
                    number=(last or 0) + 1,
                    mode=mode,
                    set_by_id=actor.user_uuid,
                    **values,
                )
        except IntegrityError as err:
            raise VersionConflict("late policy was changed concurrently") from err
        data = {"offering_uuid": str(offering), "assignment_uuid": str(assignment), "number": version.number}
        data |= {"mode": mode} | {k: str(v) for k, v in values.items()}
        audit.record(actor, "late_policy.set", ObjectRef(LATE_POLICY, version.uuid), "политика опоздания", data)
    return version.to_ref()


LATE_PARAMS = {DEDUCTION: ("percent_per_day", "max_penalty"), CAP: ("cap_percent",), MANUAL: ()}


def _late_params(mode, params):
    if mode not in LATE_MODES:
        raise ValidationError("неизвестный режим политики опоздания")
    if not isinstance(params, dict) or set(params) != set(LATE_PARAMS[mode]):
        raise ValidationError(f"параметры режима {mode}: {', '.join(LATE_PARAMS[mode]) or 'без параметров'}")
    return {name: _percent(name, value) for name, value in params.items()}


def _percent(name, value):
    if isinstance(value, bool) or not isinstance(value, int | Decimal):
        raise ValidationError(f"{name}: число")
    value = Decimal(value)
    if not value.is_finite() or not 0 <= value <= 100 or value != value.quantize(Decimal("0.01")):
        raise ValidationError(f"{name}: от 0 до 100 с двумя знаками")
    return value


def _check_number(value):
    if value is not None and (type(value) is not int or value < 0):
        raise ValidationError("expected_number: целое число или пусто")
