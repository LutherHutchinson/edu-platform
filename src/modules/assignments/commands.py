import re
from decimal import Decimal
from uuid import UUID

from django.conf import settings
from django.db import IntegrityError, connection, transaction
from django.db.models import F, Max
from django.utils import timezone

from modules.assignments import queries, submit
from modules.assignments.access import require_content
from modules.assignments.contracts import (
    CAP,
    DEDUCTION,
    IN_PROGRESS,
    KINDS,
    LATE_MODES,
    MANUAL,
    SERVICE,
    STUDENT_FAULT,
    SUBMIT,
    SUBMITTED,
    SUBMITTING,
    UNFINISHED,
)
from modules.assignments.exceptions import (
    AttemptsExhausted,
    Closed,
    Conflict,
    Forbidden,
    IdempotencyMismatch,
    LateRunRiskChanged,
    NotFound,
    SessionOpen,
    SubmissionPending,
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
    Submission,
    SubmissionArtifact,
)
from modules.audit import commands as audit
from modules.audit.contracts import ASSIGNMENT, ATTEMPT, LATE_POLICY, ObjectRef
from modules.courses import queries as courses
from modules.courses.contracts import Target
from modules.environments import commands as env_commands
from modules.environments import queries as environments
from modules.environments.contracts import ARCHIVED, PRACTICE, TEMPLATE
from modules.environments.exceptions import Busy as EnvironmentBusy
from modules.environments.exceptions import Unavailable as EnvironmentUnavailable
from modules.environments.exceptions import VersionConflict as GenerationChanged
from modules.operations import commands as operations
from modules.operations.contracts import FAILED, Event
from modules.operations.exceptions import IdempotencyMismatch as OperationMismatch
from shared.actor import ActorContext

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
        with connection.cursor() as cur:
            key = f"assignments.series:{course}:{title}"
            cur.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", [key])
        # серию нельзя удалить, повторная отправка формы не должна плодить одинаковые
        series = AssignmentSeries.objects.filter(course_id=course, title=title).order_by("id").first()
        if series is None:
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


def publish_version(actor, assignment, statement, engine, template, max_score, max_attempts, expected_number=None):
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
        if expected_number is not None and (row.current_version or 0) != expected_number:
            raise VersionConflict("assignment has another current version")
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


def submit_answer(actor, attempt, slot, content, expected_revision, idempotency_key):
    """Сохраняет ответ из формы и принимает отправку в одной транзакции."""
    if actor.user_uuid is None:
        raise Forbidden("sign in first")
    _uuid(attempt)
    _check_answer(slot, content, expected_revision)
    # здесь, а не в accept_submit: внутри этой транзакции кластер держал бы блокировку попытки
    released = _release_previous_freeze(actor, attempt)
    _require_no_transaction(actor, attempt)
    with transaction.atomic():
        row = Attempt.objects.select_for_update().filter(uuid=attempt, user_id=actor.user_uuid).first()
        if row is None:
            raise NotFound("attempt not found")
        answer = row.answers.filter(slot=slot).first()
        if row.status == IN_PROGRESS:
            if (answer.revision if answer else None) != expected_revision:
                raise VersionConflict("draft was changed")
            if answer is None or answer.content != content:
                save_answer(actor, attempt, slot, content, expected_revision)
        elif row.submit_key == idempotency_key and (answer is None or answer.content != content):
            raise IdempotencyMismatch("key is already used with another draft")
        revision, _ = submit.draft(row)
        return _accept(actor, attempt, revision, idempotency_key, released)


def drop_submit_time(actor, attempt, confirmed):
    """Студент подтвердил запуск SQL после срока: время прежних отправок с этой базой не действует."""
    with transaction.atomic():
        row = Attempt.objects.filter(uuid=attempt, user_id=actor.user_uuid).first()
        if row is None or actor.user_uuid is None:
            raise NotFound("attempt not found")
        # порядок по pk, чтобы два запуска из соседних заданий не заблокировали друг друга
        mine = Attempt.objects.select_for_update().filter(user_id=row.user_id, environment_id=row.environment_id)
        statuses = {a.pk: a.status for a in mine.order_by("pk")}
        if statuses[row.pk] != IN_PROGRESS:
            raise Conflict("attempt does not accept answers")
        now = timezone.now()
        rows = submit.database_attempts(row)
        submit.require_no_late_submission(actor, rows, now)
        # под блокировкой: крайняя дата могла пройти уже после согласия студента
        risk = submit.worst_risk(actor, rows, now)
        if risk and risk != confirmed:
            raise LateRunRiskChanged(risk)
        for kept in submit.kept_attempts(rows):
            if not submit.run_risk(actor, kept, now):
                continue
            Attempt.objects.filter(pk=kept.pk).update(submit_accepted_at=None, submit_content_hash="")
            data = {"accepted_at": kept.submit_accepted_at.isoformat()}
            ref = ObjectRef(ATTEMPT, kept.uuid)
            audit.record(actor, "assignment.submit_time_dropped", ref, "запуск SQL после срока", data)


def hold_database(actor, attempt):
    """Держит попытки с этой базой до конца транзакции вызывающего, чтобы её не сменили посреди отправки."""
    row = Attempt.objects.filter(uuid=attempt, user_id=actor.user_uuid).first()
    if row is None or actor.user_uuid is None:
        raise NotFound("attempt not found")
    # порядок по pk тот же, что в drop_submit_time, иначе взаимная блокировка
    mine = Attempt.objects.select_for_update().filter(user_id=row.user_id, environment_id=row.environment_id)
    statuses = {a.pk: a.status for a in mine.order_by("pk")}
    if SUBMITTING in statuses.values():
        raise SubmissionPending("a submission with this database is not finished")
    if statuses[row.pk] != IN_PROGRESS:
        raise Conflict("attempt does not accept answers")


def hold_idle_database(actor, environment):
    """Держит попытки с этой базой и говорит, откуда её потом восстановить; пусто, если удалять нельзя."""
    _require_service(actor)
    _uuid(environment)
    mine = Attempt.objects.select_for_update(of=("self",)).filter(environment_id=environment).order_by("pk")
    rows = list(mine.values_list("status", "assignment__series", "submit_accepted_at"))
    # сохранённое после сбоя платформы время отправки относится к нынешней базе, пересоздавать её нельзя
    if not rows or any(status == SUBMITTING or (status == IN_PROGRESS and kept) for status, _, kept in rows):
        return None
    if all(series is None for _, series, _ in rows):
        return TEMPLATE
    return queries._last_snapshot(Submission.objects.all(), environment)


def accept_submit(actor, attempt, expected_revision, idempotency_key):
    """Принимает запрос отправки: проверки и время запроса под блокировкой попытки, затем Operation."""
    if actor.user_uuid is None:
        raise Forbidden("sign in first")
    _uuid(attempt)
    submit.check_input(expected_revision, idempotency_key)
    if not settings.SUBMIT_WITH_DB_ENABLED:
        raise Unavailable("submission is not enabled")
    released = _release_previous_freeze(actor, attempt)
    _require_no_transaction(actor, attempt)
    return _accept(actor, attempt, expected_revision, idempotency_key, released)


def _require_no_transaction(actor, attempt):
    """До транзакции платформы: обращение к кластеру не держит блокировку попытки."""
    row = Attempt.objects.filter(uuid=attempt, user_id=actor.user_uuid, status=IN_PROGRESS).first()
    if row is None:
        return
    try:
        box = environments.get(actor, row.environment_id)
        unfinished = environments.has_open_transaction(actor, box.uuid, box.generation)
    except (NotFound, EnvironmentUnavailable, GenerationChanged):
        # время отправки важнее: то же самое проверит заморозка перед снимком
        return
    if unfinished:
        raise SessionOpen("finish the transaction first")


def _accept(actor, attempt, expected_revision, idempotency_key, released):
    submit.check_input(expected_revision, idempotency_key)
    if not settings.SUBMIT_WITH_DB_ENABLED:
        raise Unavailable("submission is not enabled")
    with transaction.atomic():
        row = (
            Attempt.objects.select_for_update(of=("self",))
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
        # под замком попытки: очистка берёт его же, и её результат уже виден
        if environments.get(actor, row.environment_id).status == ARCHIVED:
            raise Conflict("database was cleaned up")
        now = timezone.now()
        # после сбоя платформы и при том же черновике считается первый принятый запрос (AC-009-20, 21)
        kept = row.submit_accepted_at is not None and row.submit_content_hash == digest
        requested = row.submit_accepted_at if kept else now
        _require_open(actor, row.offering_id, row.assignment.uuid, closed=True)
        terms = submit.check_in_time(actor, row, requested)
        op = _begin_submit(actor, idempotency_key, payload)
        # от операции отказались, но воркер мог ещё не пометить её проваленной
        if op.status == FAILED or op.uuid == row.submit_operation:
            raise Conflict("idempotency key belongs to a failed submission")
        if row.submit_operation != released:
            raise Conflict("submission state was changed, retry")
        Attempt.objects.filter(pk=row.pk).update(
            status=SUBMITTING,
            submit_accepted_at=requested,
            submit_content_hash=digest,
            submit_key=idempotency_key,
            submit_operation=op.uuid,
            submit_terms=terms,
            updated_at=now,
        )
        data = {"revision": revision, "operation_uuid": str(op.uuid)}
        audit.record(actor, "attempt.submit_accepted", ObjectRef(ATTEMPT, row.uuid), "запрос отправки принят", data)
    return op


def _release_previous_freeze(actor, attempt):
    """Снимает заморозку отвергнутой отправки до транзакции: обращение к кластеру не держит блокировку попытки.

    Возвращает токен, который снят (или None); внутри транзакции он сверяется с актуальным.
    """
    row = Attempt.objects.filter(uuid=attempt, user_id=actor.user_uuid, status=IN_PROGRESS).first()
    if row is None or not row.submit_operation:
        return None
    # Пока прежняя заморозка не снята, её токен нельзя заменить
    try:
        env_commands.unfreeze(actor, row.environment_id, row.submit_operation)
    except NotFound:
        # среды уже нет, снимать нечего
        pass
    except (EnvironmentUnavailable, EnvironmentBusy) as err:
        raise Conflict("previous submission environment is still frozen") from err
    return row.submit_operation


def complete_submit(actor, operation, manifest):
    """Submission, артефакты и SubmissionAccepted одной транзакцией; повтор по той же операции даёт ту же отправку."""
    _require_service(actor)
    _uuid(operation)
    snapshot = submit.check_manifest(manifest)
    with transaction.atomic():
        row = _locked_by_operation(operation)
        if row.status == SUBMITTED:
            return row.submission.to_ref()
        if row.status != SUBMITTING:
            raise Conflict("attempt is not being submitted")
        sub = _create_submission(actor, row, snapshot)
    return sub.to_ref()


def fail_submit(actor, operation, reason):
    """Отправка не подтверждена: попытка снова открыта, время запроса и хеш черновика остаются; повтор безопасен."""
    _require_service(actor)
    _uuid(operation)
    submit.check_reason(reason)
    with transaction.atomic():
        row = _locked_by_operation(operation)
        if row.status == SUBMITTED:
            raise Conflict("attempt is already submitted")
        if row.status == SUBMITTING:
            fields = {"status": IN_PROGRESS, "submit_key": "", "updated_at": timezone.now()}
            if reason in STUDENT_FAULT:
                # время первого запроса сохраняется только при сбое по вине платформы
                fields |= {"submit_accepted_at": None, "submit_content_hash": ""}
            Attempt.objects.filter(pk=row.pk).update(**fields)
            audit.record(
                actor, "submission.failed", ObjectRef(ATTEMPT, row.uuid), "отправка не подтверждена", {"reason": reason}
            )


def _require_service(actor):
    if actor.user_uuid is not None or not actor.has_role(SERVICE):
        raise Forbidden("the command is for the service role")


def _locked_by_operation(operation):
    row = Attempt.objects.select_for_update(of=("self",)).select_related("assignment", "assignment_version")
    row = row.filter(submit_operation=operation).first()
    if row is None:
        raise NotFound("operation not found")
    return row


def _create_submission(actor, row, snapshot):
    # workflow действует от имени владельца попытки: снимок и срок читаются только для самого студента
    owner = ActorContext(user_uuid=row.user_id, correlation_id=actor.correlation_id)
    snap = environments.snapshot_ref(owner, snapshot)
    if snap.environment != row.environment_id:
        raise NotFound("snapshot is not available")
    enrollment = courses.enrollment_of(owner, row.user_id, row.offering_id)
    if enrollment is None:
        raise Conflict("student is not enrolled")
    _, digest = submit.draft(row)
    if digest != row.submit_content_hash:
        raise Conflict("draft was changed")
    terms = row.submit_terms
    if terms is None:
        raise Conflict("submission terms are not fixed")
    late = terms["late"]
    sub = Submission.objects.create(
        attempt=row,
        idempotency_key=row.submit_key,
        payload_hash=submit.payload_hash(row, digest),
        accepted_at=row.submit_accepted_at,
        enrollment=enrollment,
        engine=row.assignment_version.engine,
        engine_version=row.assignment_version.engine_version,
        manifest={"snapshot": str(snap.uuid), "draft_hash": digest},
        deadline=terms.get("deadline"),
        due_at=submit.parse_time(terms.get("due_at")),
        cutoff_at=submit.parse_time(terms.get("cutoff_at")),
        late_policy=LatePolicyVersion.objects.filter(uuid=terms["policy"]).first() if late else None,
        is_late=late,
    )
    code = {"slots": submit.slots(row), "hash": digest}
    SubmissionArtifact.objects.create(submission=sub, kind="code", manifest_entry=code)
    shot = {"snapshot": str(snap.uuid), "generation": snap.generation, "size": snap.size}
    SubmissionArtifact.objects.create(submission=sub, kind="db_snapshot", manifest_entry=shot)
    Attempt.objects.filter(pk=row.pk).update(status=SUBMITTED, updated_at=timezone.now())
    audit.record(
        actor,
        "submission.accepted",
        ObjectRef(ATTEMPT, row.uuid),
        "отправка зафиксирована",
        {"submission_uuid": str(sub.uuid), "is_late": late},
    )
    payload = {"version": 1, "occurred_at": timezone.now().isoformat(), "correlation_id": str(actor.correlation_id)}
    payload |= {"submission": str(sub.uuid), "enrollment": str(enrollment), "assignment": str(row.assignment.uuid)}
    operations.publish(actor, Event("SubmissionAccepted", payload))
    return sub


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
