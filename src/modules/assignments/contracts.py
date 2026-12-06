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
