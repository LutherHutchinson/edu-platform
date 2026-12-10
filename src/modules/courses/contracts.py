from dataclasses import dataclass
from datetime import date, datetime
from uuid import UUID

from modules.academic_structure.contracts import GroupRef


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


@dataclass(frozen=True)
class RequestDecision:
    request_uuid: UUID
    enrollment_uuid: UUID | None
    error: str | None


@dataclass(frozen=True)
class TeachingOffering:
    uuid: UUID
    title: str
    status: str
    groups: tuple[GroupRef, ...]


@dataclass(frozen=True)
class InviteSummary:
    uuid: UUID
    group_uuid: UUID
    expires_at: datetime
    max_uses: int | None
    used_count: int
    disabled_at: datetime | None


@dataclass(frozen=True)
class PendingRequest:
    uuid: UUID
    user_uuid: UUID
    full_name: str
    email: str
    group_uuid: UUID
    created_at: datetime


@dataclass(frozen=True)
class MyRequest:
    uuid: UUID
    offering_title: str
    group_uuid: UUID
    status: str
    enrollment_status: str | None


@dataclass(frozen=True)
class Target:
    type: str
    uuid: UUID


@dataclass(frozen=True)
class Availability:
    uuid: UUID
    group_uuid: UUID
    target_type: str
    target_uuid: UUID
    opens_at: datetime
    closes_at: datetime
    version: int


@dataclass(frozen=True)
class DeadlineScope:
    """Группа потока; со студентом это личное продление, без него срок группы."""

    offering: UUID
    group: UUID
    user: UUID | None = None


@dataclass(frozen=True)
class DeadlineRef:
    uuid: UUID
    number: int
    assignment_uuid: UUID
    scope: str
    due_at: datetime
    cutoff_at: datetime | None


@dataclass(frozen=True)
class StudentOffering:
    uuid: UUID
    title: str
    course_uuid: UUID
    course_title: str
    starts_on: date
    ends_on: date


@dataclass(frozen=True)
class TargetSchedule:
    target: Target
    opens_at: datetime
    closes_at: datetime


@dataclass(frozen=True)
class CourseSchedule:
    offering: StudentOffering
    targets: tuple[TargetSchedule, ...]
