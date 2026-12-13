import hashlib
import json
import re
from datetime import datetime
from uuid import UUID

from modules.assignments.contracts import IN_PROGRESS, LATE_LATER, LATE_NEVER, MANUAL, SUBMITTING
from modules.assignments.exceptions import SubmissionPending, TooLate, ValidationError
from modules.assignments.models import Attempt, AttemptAnswer, LatePolicyVersion
from modules.courses import queries as courses

KEY_MAX = 100
REASON = re.compile(r"[a-z0-9_]{1,50}")


def check_input(expected_revision, key):
    if type(expected_revision) is not int or expected_revision < 0:
        raise ValidationError("ревизия черновика: целое число от нуля")
    if not isinstance(key, str) or not 1 <= len(key) <= KEY_MAX or not key.isprintable():
        raise ValidationError("ключ идемпотентности: от 1 до 100 печатных знаков")


def check_manifest(manifest):
    """Манифест от workflow: только uuid снимка; остальное команда берёт из своих таблиц."""
    if not isinstance(manifest, dict) or set(manifest) != {"snapshot"} or not isinstance(manifest["snapshot"], str):
        raise ValidationError('манифест: {"snapshot": uuid}')
    try:
        return UUID(manifest["snapshot"])
    except ValueError:
        raise ValidationError("манифест: snapshot должен быть uuid") from None


def check_reason(reason):
    if not isinstance(reason, str) or not REASON.fullmatch(reason):
        raise ValidationError("причина: строчные латинские буквы, цифры и подчёркивание, до 50 знаков")


def draft(attempt):
    """Сумма ревизий слотов (любое сохранение её растит) и хеш содержимого."""
    rows = AttemptAnswer.objects.filter(attempt=attempt).order_by("slot").values_list("slot", "content", "revision")
    rows = list(rows)
    text = json.dumps([[slot, content] for slot, content, _ in rows], ensure_ascii=False)
    return sum(rev for _, _, rev in rows), hashlib.sha256(text.encode()).hexdigest()


def payload_hash(attempt, digest):
    return hashlib.sha256(f"{attempt.uuid}:{digest}".encode()).hexdigest()


def check_in_time(actor, attempt, now):
    """Срок и политика опоздания на момент запроса; без политики просрочка отклоняется так же, как при manual."""
    found = courses.effective_deadline(actor, attempt.user_id, attempt.offering_id, attempt.assignment.uuid)
    if found is None:
        return {"late": False}
    late = now > found.due_at
    terms = {
        "deadline": str(found.uuid),
        "due_at": found.due_at.isoformat(),
        "cutoff_at": found.cutoff_at.isoformat() if found.cutoff_at else None,
        "late": late,
    }
    if not late:
        return terms
    if found.cutoff_at is not None and now > found.cutoff_at:
        raise TooLate("the cutoff has passed")
    policy = last_policy(attempt)
    if policy is None or policy.mode == MANUAL:
        raise TooLate("the due time has passed")
    return terms | {"policy": str(policy.uuid)}


def database_attempts(attempt):
    """Незавершённые попытки на той же базе: у заданий серии она общая."""
    # одним запросом: между двумя чтениями повторная отправка сменит статус и выпадет из обоих
    rows = Attempt.objects.select_related("assignment").filter(
        user_id=attempt.user_id, environment_id=attempt.environment_id, status__in=(IN_PROGRESS, SUBMITTING)
    )
    return list(rows)


def kept_attempts(rows):
    """Неотправленные попытки с сохранённым временем."""
    return [a for a in rows if a.status == IN_PROGRESS and a.submit_accepted_at is not None]


def run_risk(actor, attempt, now):
    """Что отнимет у сохранённой отправки изменение базы сейчас."""
    try:
        terms = check_in_time(actor, attempt, now)
    except TooLate:
        return LATE_NEVER
    return LATE_LATER if terms["late"] else None


def worst_risk(actor, rows, now):
    """Худшее из последствий для сохранённых отправок: его и подтверждает студент."""
    risks = {run_risk(actor, a, now) for a in kept_attempts(rows)}
    return next((risk for risk in (LATE_NEVER, LATE_LATER) if risk in risks), None)


def require_no_late_submission(actor, rows, now):
    """Пока просроченная отправка с этой базой не завершена, изменения попали бы в её снимок."""
    if any(run_risk(actor, a, now) for a in rows if a.status == SUBMITTING):
        raise SubmissionPending("a submission with this database is not finished")


def parse_time(value):
    return datetime.fromisoformat(value) if value else None


def slots(attempt):
    rows = AttemptAnswer.objects.filter(attempt=attempt).order_by("slot").values_list("slot", "content")
    return dict(rows)


def last_policy(attempt):
    rows = LatePolicyVersion.objects.filter(offering_id=attempt.offering_id, assignment=attempt.assignment)
    return rows.order_by("-number").first()
