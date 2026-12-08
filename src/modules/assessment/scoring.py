from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import NamedTuple

from modules.assessment.exceptions import ValidationError
from modules.assignments.contracts import CAP, DEDUCTION, LatePolicyRef

HUNDRED = Decimal(100)
CENT = Decimal("0.01")
DAY = timedelta(days=1)


class Score(NamedTuple):
    final: Decimal
    penalty_percent: Decimal


def final_score(
    raw: Decimal, max_score: Decimal, accepted_at: datetime, due_at: datetime | None, policy: LatePolicyRef | None
) -> Score:
    """Итог по политике, закреплённой за отправкой; округление один раз в конце, половина вверх."""
    if not 0 <= raw <= max_score:
        raise ValidationError("балл должен быть от нуля до максимума задания")
    late = due_at is not None and accepted_at > due_at
    if not late or policy is None:
        return Score(_cents(raw), Decimal(0))
    if policy.mode == CAP:
        return Score(_cents(min(raw, max_score * policy.cap_percent / HUNDRED)), Decimal(0))
    if policy.mode == DEDUCTION:
        penalty = _penalty(policy, _started_days(accepted_at - due_at))
        return Score(_cents(raw * (HUNDRED - penalty) / HUNDRED), penalty)
    return Score(_cents(raw), Decimal(0))


def _started_days(late_by):
    full, rest = divmod(late_by, DAY)
    return full + (1 if rest else 0)


def _penalty(policy, days):
    penalty = days * policy.percent_per_day
    if policy.max_penalty is not None:
        penalty = min(penalty, policy.max_penalty)
    return min(penalty, HUNDRED)


def _cents(value):
    return value.quantize(CENT, rounding=ROUND_HALF_UP)
