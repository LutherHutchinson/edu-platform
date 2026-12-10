from dataclasses import dataclass
from uuid import UUID


@dataclass(frozen=True)
class LectureRef:
    uuid: UUID
    course_uuid: UUID
    slug: str
    number: int
    checksum: str


@dataclass(frozen=True)
class ArticleRef:
    uuid: UUID
    slug: str
    number: int
    checksum: str


@dataclass(frozen=True)
class MaterialView:
    uuid: UUID
    course_uuid: UUID | None
    slug: str
    number: int
    title: str
    html: str
