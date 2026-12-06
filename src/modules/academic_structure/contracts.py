from dataclasses import dataclass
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
