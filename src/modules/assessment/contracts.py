from dataclasses import dataclass
from decimal import Decimal
from uuid import UUID

AUTO = "auto"
MANUAL = "manual"
SOURCES = (AUTO, MANUAL)


@dataclass(frozen=True)
class CriterionRef:
    key: str
    weight: Decimal
    title: str


@dataclass(frozen=True)
class CriteriaRef:
    """Публичная часть версии критериев: запросов проверки и эталона здесь нет."""

    uuid: UUID
    assignment_version: UUID
    checksum: str
    options: dict
    criteria: tuple[CriterionRef, ...]


@dataclass(frozen=True)
class GradeRef:
    uuid: UUID
    submission: UUID
    number: int
    source: str
    raw_score: Decimal
    penalty_percent: Decimal
    final_score: Decimal
