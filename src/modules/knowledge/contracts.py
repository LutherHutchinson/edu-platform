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
    files: tuple[UUID, ...] = ()


@dataclass(frozen=True)
class ArticleCard:
    uuid: UUID
    title: str
    subject: str
    topic: str
    summary_html: str
    example_html: str


@dataclass(frozen=True)
class MaterialItem:
    uuid: UUID
    slug: str
    title: str
    number: int


@dataclass(frozen=True)
class MaterialSource:
    uuid: UUID
    course_uuid: UUID | None
    slug: str
    number: int
    markdown: str
    subject: str = ""
    topic: str = ""
    files: tuple[UUID, ...] = ()
