from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

SERVICE = "service"


@dataclass(frozen=True)
class UploadRef:
    uuid: UUID
    name: str
    size: int
    expires_at: datetime


@dataclass(frozen=True)
class FileRef:
    uuid: UUID
    name: str
    content_type: str
    size: int
    sha256: str
