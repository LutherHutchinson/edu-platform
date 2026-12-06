from dataclasses import dataclass
from uuid import UUID

PRACTICE = "practice"
SANDBOX = "sandbox"
CHECK = "check"
KINDS = (PRACTICE, SANDBOX, CHECK)

PROVISIONING = "provisioning"
READY = "ready"
RESETTING = "resetting"
ARCHIVING = "archiving"
ARCHIVED = "archived"
FAILED = "failed"
STATUSES = (PROVISIONING, READY, RESETTING, ARCHIVING, ARCHIVED, FAILED)

TEMPLATE = "template"
SNAPSHOT = "snapshot"
ARCHIVE = "archive"
ORIGINS = (TEMPLATE, SNAPSHOT, ARCHIVE)


@dataclass(frozen=True)
class EnvironmentRef:
    """Состояние среды для вызывающих модулей; имя базы и роли сюда не входят."""

    uuid: UUID
    kind: str
    profile: str
    status: str
    generation: int
    engine: str
    engine_version: str
