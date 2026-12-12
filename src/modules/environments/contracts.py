from dataclasses import dataclass, field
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

PREPARING = "preparing"
SNAPSHOT_READY = "ready"
SNAPSHOT_FAILED = "failed"
ABANDONED = "abandoned"
SNAPSHOT_STATUSES = (PREPARING, SNAPSHOT_READY, SNAPSHOT_FAILED, ABANDONED)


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
    frozen: bool = False


@dataclass(frozen=True)
class TableRef:
    """Имена таблицы и её столбцов для подсказок редактора."""

    name: str
    columns: tuple[str, ...]


@dataclass(frozen=True)
class FreezeRef:
    token: UUID
    generation: int


@dataclass(frozen=True)
class SnapshotRef:
    """Снимок для хранения в отправке; имя базы сюда не входит."""

    uuid: UUID
    generation: int
    size: int
    environment: UUID


@dataclass(frozen=True)
class EnvTarget:
    """Адрес поколения для модуля execution; единственное место, где имя базы покидает environments."""

    db_name: str = field(repr=False)
    generation: int
    generation_uuid: UUID
    engine: str
    engine_version: str
    kind: str


@dataclass(frozen=True)
class TemplateRef:
    """Шаблон без скрипта: сценарий создания базы читает только провижининг."""

    uuid: UUID
    engine: str
    engine_version: str
