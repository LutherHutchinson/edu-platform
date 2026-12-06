from dataclasses import dataclass
from datetime import datetime
from uuid import UUID


@dataclass(frozen=True)
class GroupRef:
    uuid: UUID
    code: str
    title: str
    admission_year: int


@dataclass(frozen=True)
class Membership:
    uuid: UUID
    user_uuid: UUID
    group_uuid: UUID
    version: int


@dataclass(frozen=True)
class TransferRecord:
    uuid: UUID
    user_uuid: UUID
    from_group_uuid: UUID
    to_group_uuid: UUID
    reason: str
    performed_by_uuid: UUID
    created_at: datetime
