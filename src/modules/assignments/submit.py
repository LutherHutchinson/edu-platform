import hashlib
import json
import re
from uuid import UUID

from modules.assignments.contracts import MANUAL
from modules.assignments.exceptions import TooLate, ValidationError
from modules.assignments.models import AttemptAnswer, LatePolicyVersion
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
    """Срок и политика опоздания; без политики просрочка отклоняется так же, как при manual."""
    found = courses.effective_deadline(actor, attempt.user_id, attempt.offering_id, attempt.assignment.uuid)
    if found is None or now <= found.due_at:
        return
    if found.cutoff_at is not None and now > found.cutoff_at:
        raise TooLate("the cutoff has passed")
    if _late_mode(attempt) == MANUAL:
        raise TooLate("the due time has passed")


def slots(attempt):
    rows = AttemptAnswer.objects.filter(attempt=attempt).order_by("slot").values_list("slot", "content")
    return dict(rows)


def last_policy(attempt):
    rows = LatePolicyVersion.objects.filter(offering_id=attempt.offering_id, assignment=attempt.assignment)
    return rows.order_by("-number").first()


def _late_mode(attempt):
    last = last_policy(attempt)
    return last.mode if last else MANUAL
