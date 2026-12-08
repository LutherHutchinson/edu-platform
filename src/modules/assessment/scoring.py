from datetime import datetime
from decimal import Decimal
from typing import NamedTuple

from modules.assignments.contracts import LatePolicyRef


class Score(NamedTuple):
    final: Decimal
    penalty_percent: Decimal


def final_score(
    raw: Decimal, max_score: Decimal, accepted_at: datetime, due_at: datetime | None, policy: LatePolicyRef | None
) -> Score:
    raise NotImplementedError
