from dataclasses import dataclass
from uuid import UUID

SCHEMA = 1
# лимиты читаются из модуля при каждой проверке, чтобы тесты могли их снижать
MAX_ARCHIVE = 20 * 1024 * 1024
MAX_ENTRIES = 500
MAX_UNPACKED = 100 * 1024 * 1024
MAX_FILE = 10 * 1024 * 1024
MAX_TEXT = 1024 * 1024
MAX_MANIFEST = 256 * 1024
MAX_RATIO = 200
# на коротких файлах коэффициент сжатия ничего не значит
MIN_RATIO_SIZE = 64 * 1024
MAX_NAME = 200
MAX_ERRORS = 50

KINDS = ("lectures", "articles", "templates", "assignments", "attachments")


@dataclass(frozen=True)
class PackageError:
    path: str
    code: str
    message: str


@dataclass(frozen=True)
class PackageReport:
    ok: bool
    errors: tuple[PackageError, ...]
    release: int | None
    counts: dict
    sha256: str


@dataclass(frozen=True)
class ReleaseRef:
    uuid: UUID
    course: UUID
    number: int
    sha256: str
    active: bool
