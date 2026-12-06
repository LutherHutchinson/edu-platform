from dataclasses import dataclass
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
