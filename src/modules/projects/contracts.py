from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

APK = "apk"
DIGITAL_SERVICES = "digital_services"
CONTEXTS = (APK, DIGITAL_SERVICES)

TITLE_LIMIT = 200
REASON_LIMIT = 500
MAX_POSITION = 100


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
