import re
from decimal import Decimal
from uuid import UUID

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import F, Max
from django.utils import timezone

from modules.assignments import submit
from modules.assignments.access import require_content
from modules.assignments.contracts import (
    CAP,
    DEDUCTION,
    IN_PROGRESS,
    KINDS,
    LATE_MODES,
    MANUAL,
    SUBMIT,
    SUBMITTING,
    UNFINISHED,
)
from modules.assignments.exceptions import (
    AttemptsExhausted,
    Closed,
    Conflict,
    Forbidden,
    IdempotencyMismatch,
    NotFound,
    Unavailable,
    ValidationError,
    VersionConflict,
)
from modules.assignments.models import (
    Assignment,
    AssignmentSeries,
    AssignmentVersion,
    Attempt,
    AttemptAnswer,
    LatePolicyVersion,
)
from modules.audit import commands as audit
from modules.audit.contracts import ASSIGNMENT, ATTEMPT, LATE_POLICY, ObjectRef
from modules.courses import queries as courses
from modules.courses.contracts import Target
from modules.environments import commands as env_commands
from modules.environments import queries as environments
from modules.environments.contracts import PRACTICE
from modules.operations import commands as operations
from modules.operations.exceptions import IdempotencyMismatch as OperationMismatch

SLUG = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")
TITLE_LIMIT = 200
STATEMENT_LIMIT = 100_000
MAX_SCORE = Decimal("10000")
MAX_ATTEMPTS = 1000
MAX_POSITION = 1000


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
    if position is not None and (type(position) is not int or not 1 <= position <= MAX_POSITION):
        raise ValidationError(f"позиция в серии: целое число от 1 до {MAX_POSITION}")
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
    if (
        not value
        or len(value) > limit
        or "\x00" in value
        or not _utf8(value)
        or (printable and not value.isprintable())
    ):
        raise ValidationError(f"{name}: от 1 до {limit} знаков")
    return value


def _utf8(value):
    """Непарные суррогаты не кодируются и ломают запись в PostgreSQL."""
    try:
        value.encode()
    except UnicodeEncodeError:
        return False
    return True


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


SLOT = re.compile(r"[A-Za-z0-9-]{1,64}")
ANSWER_BYTES = 1024 * 1024
MAX_SLOTS = 50


def start_attempt(actor, offering, assignment):
    """Новая попытка студента или его незавершённая; отказ без доступа один и тот же."""
    _uuid(offering)
    _uuid(assignment)
    course = courses.course_of(actor, offering)
    with transaction.atomic():
        row = Assignment.objects.filter(uuid=assignment, course_id=course).select_related("series").first()
        version = row and row.current_version and row.versions.get(number=row.current_version)
        if not version:
            raise NotFound("not found")
        mine = Attempt.objects.filter(user_id=actor.user_uuid, offering_id=offering, assignment=row)
        unfinished = mine.filter(status__in=UNFINISHED).first()
        if unfinished:
            return unfinished.to_ref()
        _require_open(actor, offering, assignment, closed=mine.exists())
        count = mine.count()
        if count >= version.max_attempts:
            raise AttemptsExhausted("all attempts are used")
        scope = row.series.uuid if row.series_id else row.uuid
        env = env_commands.ensure(actor, actor.user_uuid, offering, PRACTICE, scope, version.environment_template_id)
        if (env.engine, env.engine_version) != (version.engine, version.engine_version):
            raise Conflict("environment of the series runs another engine")
        try:
            with transaction.atomic():
                attempt = Attempt.objects.create(
                    user_id=actor.user_uuid,
                    offering_id=offering,
                    assignment=row,
                    assignment_version=version,
                    number=count + 1,
                    environment_id=env.uuid,
                )
        except IntegrityError:
            # параллельный вызов успел создать попытку раньше
            winner = mine.filter(status__in=UNFINISHED).first()
            if winner is None:
                raise Conflict("attempt was changed concurrently") from None
            return winner.to_ref()
        data = {"offering_uuid": str(offering), "assignment_uuid": str(assignment), "number": attempt.number}
        data |= {"version": version.number, "environment_uuid": str(env.uuid)}
        audit.record(actor, "attempt.started", ObjectRef(ATTEMPT, attempt.uuid), "начало попытки", data)
    return attempt.to_ref()


def save_answer(actor, attempt, slot, content, expected_revision):
    """Черновик слота меняется только по ожидаемой ревизии; в аудит ответы не пишутся."""
    if actor.user_uuid is None:
        raise Forbidden("sign in first")
    _uuid(attempt)
    _check_answer(slot, content, expected_revision)
    with transaction.atomic():
        row = Attempt.objects.select_for_update().filter(uuid=attempt, user_id=actor.user_uuid).first()
        if row is None:
            raise NotFound("attempt not found")
        if row.status != IN_PROGRESS:
            raise Conflict("attempt does not accept answers")
        _require_open(actor, row.offering_id, row.assignment.uuid, closed=True)
        answer = AttemptAnswer.objects.filter(attempt=row, slot=slot)
        if expected_revision is None:
            return _first_answer(row, slot, content)
        if not answer.filter(revision=expected_revision).update(
            content=content, revision=F("revision") + 1, updated_at=timezone.now()
        ):
            raise VersionConflict("answer was changed")
        return answer.get().to_ref()


def _first_answer(attempt, slot, content):
    if AttemptAnswer.objects.filter(attempt=attempt, slot=slot).exists():
        raise VersionConflict("answer was changed")
    if AttemptAnswer.objects.filter(attempt=attempt).count() >= MAX_SLOTS:
        raise ValidationError(f"в попытке не больше {MAX_SLOTS} слотов")
    return AttemptAnswer.objects.create(attempt=attempt, slot=slot, content=content).to_ref()


def accept_submit(actor, attempt, expected_revision, idempotency_key):
    """Принимает запрос отправки: проверки и время запроса под блокировкой попытки, затем Operation."""
    if actor.user_uuid is None:
        raise Forbidden("sign in first")
    _uuid(attempt)
    submit.check_input(expected_revision, idempotency_key)
    if not settings.SUBMIT_WITH_DB_ENABLED:
        raise Unavailable("submission is not enabled")
    with transaction.atomic():
        row = (
            Attempt.objects.select_for_update()
            .select_related("assignment")
            .filter(uuid=attempt, user_id=actor.user_uuid)
        )
        row = row.first()
        if row is None:
            raise NotFound("attempt not found")
        revision, digest = submit.draft(row)
        payload = submit.payload_hash(row, digest)
        if row.status != IN_PROGRESS:
            return _replay(actor, row, idempotency_key, payload)
        if revision != expected_revision:
            raise VersionConflict("draft was changed")
        now = timezone.now()
        _require_open(actor, row.offering_id, row.assignment.uuid, closed=True)
        submit.check_in_time(actor, row, now)
        op = _begin_submit(actor, idempotency_key, payload)
        Attempt.objects.filter(pk=row.pk).update(
            status=SUBMITTING,
            submit_accepted_at=now,
            submit_content_hash=digest,
            submit_key=idempotency_key,
            submit_operation=op.uuid,
            updated_at=now,
        )
        data = {"revision": revision, "operation_uuid": str(op.uuid)}
        audit.record(actor, "attempt.submit_accepted", ObjectRef(ATTEMPT, row.uuid), "запрос отправки принят", data)
    return op


def _replay(actor, row, key, payload):
    """Повтор того же запроса даёт ту же операцию; другой ключ на уже отправляемую попытку это conflict."""
    if row.submit_key != key:
        raise Conflict("attempt is already submitted")
    return _begin_submit(actor, key, payload)


def _begin_submit(actor, key, payload):
    try:
        return operations.begin(actor, SUBMIT, key, payload)
    except OperationMismatch:
        raise IdempotencyMismatch("key is already used with another draft") from None


def _require_open(actor, offering, assignment, closed):
    """Закрытое задание с попыткой даёт closed, без попытки - тот же not_found, что и везде."""
    try:
        courses.check_access(actor, actor.user_uuid, offering, Target("assignment", assignment), timezone.now())
    except NotFound:
        raise Closed("assignment is closed") if closed else NotFound("not found") from None


def _check_answer(slot, content, expected_revision):
    if not isinstance(slot, str) or not SLOT.fullmatch(slot):
        raise ValidationError("слот: латинские буквы, цифры и дефис, до 64 знаков")
    if not isinstance(content, str) or "\x00" in content or not _utf8(content) or len(content.encode()) > ANSWER_BYTES:
        raise ValidationError("ответ: строка без нулевых символов до 1 МБ")
    if expected_revision is not None and (type(expected_revision) is not int or expected_revision < 1):
        raise ValidationError("revision: целое число от 1 или пусто")
