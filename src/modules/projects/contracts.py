from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

APK = "apk"
DIGITAL_SERVICES = "digital_services"
CONTEXTS = (APK, DIGITAL_SERVICES)

TITLE_LIMIT = 200
REASON_LIMIT = 500
MAX_POSITION = 100
LABEL_LIMIT = 100
# срок вне этих границ ломает вывод дат и выбор из БД
DUE_MIN = datetime(2000, 1, 1, tzinfo=UTC)
DUE_MAX = datetime(2100, 1, 1, tzinfo=UTC)
NOTE_LIMIT = 2000
# каждая точка это полная копия базы проекта
CHECKPOINT_LIMIT = 10


@dataclass(frozen=True)
class TopicRef:
    uuid: UUID
    offering: UUID
    title: str


@dataclass(frozen=True)
class StageRef:
    uuid: UUID
    offering: UUID
    position: int
    title: str
    due_at: datetime | None


@dataclass(frozen=True)
class ProjectRef:
    uuid: UUID
    offering: UUID
    user: UUID
    topic: UUID | None
    topic_confirmed: bool
    context: str | None


@dataclass(frozen=True)
class ChangeRef:
    context_from: str | None
    context_to: str
    reason: str
    actor: UUID
    created_at: datetime


@dataclass(frozen=True)
class CheckpointRef:
    uuid: UUID
    project: UUID
    label: str
    generation: int
    size: int
    created_at: datetime
    # этап, перед закрытием которого точку сделала платформа
    stage: UUID | None = None


@dataclass(frozen=True)
class SubmissionRef:
    uuid: UUID
    project: UUID
    stage: UUID
    snapshot: UUID
    generation: int
    size: int
    note: str
    created_at: datetime
    checksum: str | None = None


@dataclass(frozen=True)
class ClosureRef:
    uuid: UUID
    project: UUID
    stage: UUID
    actor: UUID
    created_at: datetime
