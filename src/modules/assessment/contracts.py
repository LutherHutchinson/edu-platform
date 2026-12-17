from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from uuid import UUID

QUEUED = "queued"
RUNNING = "running"
COMPLETED = "completed"
TECHNICAL_FAILURE = "technical_failure"
RUN_STATUSES = (QUEUED, RUNNING, COMPLETED, TECHNICAL_FAILURE)
ACTIVE = (QUEUED, RUNNING)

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


@dataclass(frozen=True)
class RunRef:
    uuid: UUID
    submission: UUID
    number: int
    status: str
    criteria_version: UUID


@dataclass(frozen=True)
class CriterionResultRef:
    """Результат по критерию для студента и преподавателя: без запроса и эталона."""

    key: str
    title: str
    passed: bool
    timed_out: bool
    score: Decimal
    message: str


@dataclass(frozen=True)
class ResultRef:
    submission: UUID
    run_number: int | None
    status: str | None
    criteria: tuple[CriterionResultRef, ...]
    grade: GradeRef | None
    failure_kind: str = ""


@dataclass(frozen=True)
class CheckRef:
    """Скрытый запрос критерия; только для сервисной роли, эталона здесь нет."""

    key: str
    query: str


@dataclass(frozen=True)
class GradeRevisionRef:
    """Ревизия оценки для преподавателя; у автоматической нет автора и причины."""

    number: int
    source: str
    raw_score: Decimal
    penalty_percent: Decimal
    final_score: Decimal
    reason: str
    author: UUID | None
    created_at: datetime


@dataclass(frozen=True)
class ReviewSummary:
    """Статус последнего запуска и текущий итог; None значит, что запуска или оценки нет."""

    status: str | None
    final_score: Decimal | None
