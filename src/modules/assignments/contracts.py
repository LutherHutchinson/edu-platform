from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from uuid import UUID

GRADED = "graded"
TRAINER = "trainer"
KINDS = (GRADED, TRAINER)


@dataclass(frozen=True)
class SeriesRef:
    uuid: UUID
    course_uuid: UUID
    title: str


@dataclass(frozen=True)
class AssignmentRef:
    uuid: UUID
    course_uuid: UUID
    series_uuid: UUID | None
    series_position: int | None
    slug: str
    kind: str
    current_version: int | None


@dataclass(frozen=True)
class VersionRef:
    uuid: UUID
    assignment_uuid: UUID
    number: int
    engine: str
    engine_version: str
    max_score: Decimal
    max_attempts: int


DEDUCTION = "deduction"
CAP = "cap"
MANUAL = "manual"
LATE_MODES = (DEDUCTION, CAP, MANUAL)


@dataclass(frozen=True)
class LatePolicyRef:
    uuid: UUID
    offering_uuid: UUID
    assignment_uuid: UUID
    number: int
    mode: str
    percent_per_day: Decimal | None
    max_penalty: Decimal | None
    cap_percent: Decimal | None


IN_PROGRESS = "in_progress"
# что теряет студент, запуская SQL после срока при сохранённом времени отправки
LATE_LATER = "later"
LATE_NEVER = "never"
SUBMITTING = "submitting"
SUBMITTED = "submitted"
UNFINISHED = (IN_PROGRESS, SUBMITTING)

SUBMIT = "assignments.submit"
SUBMIT_ATTEMPTS = 3
SERVICE = "service"
# причины окончательного сбоя по вине студента: база не помещается в снимок, транзакция не завершена
STUDENT_FAULT = ("snapshot_refused", "session_open")
ARTIFACT_KINDS = ("code", "file", "db_snapshot")


@dataclass(frozen=True)
class AttemptRef:
    uuid: UUID
    assignment_uuid: UUID
    version: int
    number: int
    status: str
    environment_uuid: UUID


@dataclass(frozen=True)
class AnswerRef:
    attempt_uuid: UUID
    slot: str
    revision: int


@dataclass(frozen=True)
class StatementRef:
    """Условие версии для студента: без критериев и тестов."""

    assignment_uuid: UUID
    version: int
    statement: str
    engine: str
    engine_version: str
    max_attempts: int


@dataclass(frozen=True)
class DraftRef:
    slot: str
    content: str
    revision: int
    saved_at: datetime


@dataclass(frozen=True)
class AttemptView:
    ref: AttemptRef
    statement: StatementRef
    drafts: dict  # слот: DraftRef


@dataclass(frozen=True)
class AttemptSubmission:
    submission: UUID | None
    failed: bool


@dataclass(frozen=True)
class ArtifactRef:
    kind: str
    entry: dict


@dataclass(frozen=True)
class SubmissionRef:
    uuid: UUID
    attempt_uuid: UUID
    accepted_at: datetime
    is_late: bool
    due_at: datetime | None
    cutoff_at: datetime | None
    engine: str
    engine_version: str
    artifacts: tuple[ArtifactRef, ...]


@dataclass(frozen=True)
class GradingTerms:
    """Условия оценки отправки: максимум, время приёма, срок и политика, закреплённые за ней."""

    submission: UUID
    assignment: UUID
    assignment_version: UUID
    max_score: Decimal
    accepted_at: datetime
    due_at: datetime | None
    late_policy: LatePolicyRef | None
    enrollment: UUID | None
    user: UUID
    snapshot: UUID | None
    engine: str
    engine_version: str


@dataclass(frozen=True)
class ReviewItem:
    """Строка списка работ преподавателя."""

    submission: UUID
    student: UUID
    assignment: UUID
    accepted_at: datetime
    is_late: bool


@dataclass(frozen=True)
class ReviewPage:
    items: tuple[ReviewItem, ...]
    page: int
    has_next: bool


@dataclass(frozen=True)
class AssignmentItem:
    """Строка списка заданий автора."""

    uuid: UUID
    slug: str
    kind: str
    title: str
    series_title: str
    series_position: int | None
    current_version: int | None


@dataclass(frozen=True)
class VersionSource:
    """Задание и исходный текст текущей версии для формы автора; без версии номер 0."""

    assignment_uuid: UUID
    course_uuid: UUID
    slug: str
    kind: str
    version_uuid: UUID | None
    number: int
    statement: str
    template_uuid: UUID | None
    max_score: Decimal | None
    max_attempts: int | None
