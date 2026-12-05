from dataclasses import dataclass
from datetime import date, datetime
from uuid import UUID


@dataclass(frozen=True)
class CourseRef:
    uuid: UUID
    code: str
    title: str


@dataclass(frozen=True)
class ReleaseRef:
    uuid: UUID
    course_uuid: UUID
    number: int


@dataclass(frozen=True)
class OfferingRef:
    uuid: UUID
    release_uuid: UUID
    title: str
    starts_on: date
    ends_on: date
    status: str
    group_uuids: tuple[UUID, ...]


@dataclass(frozen=True)
class TeacherAssignment:
    uuid: UUID
    offering_uuid: UUID
    user_uuid: UUID
    group_uuid: UUID | None


@dataclass(frozen=True)
class NewInvite:
    """Значение кода есть только здесь, в БД остаётся хеш."""

    uuid: UUID
    code: str
    offering_uuid: UUID
    group_uuid: UUID
    expires_at: datetime
    max_uses: int | None


@dataclass(frozen=True)
class JoinRequestRef:
    uuid: UUID
    offering_uuid: UUID
    group_uuid: UUID
    status: str
