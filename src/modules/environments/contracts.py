from dataclasses import dataclass, field
from datetime import datetime
from uuid import UUID

PRACTICE = "practice"
SANDBOX = "sandbox"
CHECK = "check"
PROJECT = "project"
KINDS = (PRACTICE, SANDBOX, CHECK, PROJECT)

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


POSTGRESQL = "postgresql"
SQLITE = "sqlite"
# версию учебной СУБД задаёт платформа: PostgreSQL совпадает с образом learning-db, SQLite с образом runner
ENGINE_VERSIONS = {POSTGRESQL: "18", SQLITE: "3.46.1"}
# движки, для которых платформа умеет создавать шаблоны и среды
PROVISIONED_ENGINES = (POSTGRESQL, SQLITE)
TITLE_LIMIT = 100
# системный шаблон песочницы: пустая база, которую студент наполняет сам
SANDBOX_SCRIPT = "SELECT 1;"
SANDBOX_TITLE = "Песочница"
SCRIPT_LIMIT = 100_000
ERROR_LIMIT = 500

CHECK_QUEUED = "queued"
CHECK_PASSED = "passed"
CHECK_FAILED = "failed"
# у шаблона нет строки проверки: он заведён не через create_template
UNCHECKED = "unchecked"
CHECK_STATUSES = (CHECK_QUEUED, CHECK_PASSED, CHECK_FAILED)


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
    # пусто у снимков практики и у сделанных без подсчёта
    checksum: str | None = None


@dataclass(frozen=True)
class SavedState:
    """Снимок описывает поколение, пока в нём ничего не запускали после since; since пусто, если не запускали вовсе."""

    generation: UUID
    since: datetime | None
    size: int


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


@dataclass(frozen=True)
class TemplateItem:
    """Строка списка шаблонов с результатом проверки; скрипта здесь нет."""

    uuid: UUID
    title: str
    engine: str
    engine_version: str
    created_at: datetime
    status: str
    error: str
    line: int | None
