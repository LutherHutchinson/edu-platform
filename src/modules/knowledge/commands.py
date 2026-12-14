import hashlib
import re
from uuid import UUID

from django.db import IntegrityError, transaction

from modules.audit import commands as audit
from modules.audit.contracts import ARTICLE, FILE, LECTURE, ObjectRef
from modules.knowledge.access import check_text, require_content
from modules.knowledge.exceptions import ValidationError, VersionConflict
from modules.knowledge.models import Lecture, LectureVersion, ReferenceArticle, ReferenceArticleVersion
from modules.storage import queries as storage
from modules.storage.exceptions import ChecksumMismatch

SLUG = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")
CHECKSUM = re.compile(r"[0-9a-f]{64}")
NAME_LIMIT = 63
FILES_LIMIT = 10


def load_lecture(actor, course, slug, markdown, attachments, checksum, expected_number=None):
    """Новая неизменяемая версия лекции курса; attachments это полный список её файлов."""
    require_content(actor)
    if not isinstance(course, UUID):
        raise ValidationError("курс должен быть UUID")
    _check(slug, markdown, checksum)
    files = _ids(attachments)
    _check_expected(expected_number)
    # до транзакции: событие о повреждённом файле не должно откатиться вместе с отказом
    added = [f for f in files if f not in _attached(Lecture.objects.filter(course_uuid=course, slug=slug).first())]
    _verify(actor, added)
    with transaction.atomic():
        lecture = _locked(Lecture, course_uuid=course, slug=slug)
        _match(lecture, expected_number)
        if set(files) - set(added) - set(_attached(lecture)):
            raise VersionConflict("material was changed")
        number = (lecture.current_version or 0) + 1
        version = LectureVersion.objects.create(
            lecture=lecture,
            number=number,
            markdown=markdown,
            checksum=checksum,
            attachments=[str(f) for f in files],
        )
        _switch(lecture, number)
        data = {"course_uuid": str(course), "slug": slug, "number": number, "checksum": checksum}
        audit.record(actor, "material.version_loaded", ObjectRef(LECTURE, lecture.uuid), "загрузка лекции", data)
    return version.to_ref()


def load_article(actor, slug, markdown, checksum, subject=None, topic=None, expected_number=None):
    """Новая неизменяемая версия статьи; без subject и topic остаются прежние."""
    require_content(actor)
    _check(slug, markdown, checksum)
    place = {"subject": _name("subject", subject), "topic": _name("topic", topic)}
    _check_expected(expected_number)
    with transaction.atomic():
        article = _locked(ReferenceArticle, slug=slug)
        _match(article, expected_number)
        number = (article.current_version or 0) + 1
        version = ReferenceArticleVersion.objects.create(
            article=article, number=number, markdown=markdown, checksum=checksum
        )
        _switch(article, number)
        _move(article, place)
        data = {
            "slug": slug,
            "number": number,
            "checksum": checksum,
            "subject": article.subject,
            "topic": article.topic,
        }
        audit.record(actor, "material.version_loaded", ObjectRef(ARTICLE, article.uuid), "загрузка статьи", data)
    return version.to_ref()


def _ids(attachments):
    if not isinstance(attachments, list | tuple) or len(attachments) > FILES_LIMIT:
        raise ValidationError(f"вложения: список до {FILES_LIMIT} файлов")
    try:
        ids = [f if isinstance(f, UUID) else UUID(f) for f in attachments]
    except (ValueError, TypeError, AttributeError):
        raise ValidationError("вложение: идентификатор файла") from None
    if len(set(ids)) != len(ids):
        raise ValidationError("один файл приложен дважды")
    return ids


def _attached(lecture):
    if lecture is None or not lecture.current_version:
        return []
    return [UUID(f) for f in lecture.versions.get(number=lecture.current_version).attachments]


def _verify(actor, files):
    try:
        storage.attachable(actor, files)
    except ChecksumMismatch as err:
        audit.record(actor, "file.checksum_mismatch", ObjectRef(FILE, err.version), "прикрепление", {})
        raise ValidationError("файл повреждён, загрузите его заново") from err


def _locked(model, **key):
    """Строка материала под блокировкой; параллельная первая загрузка создаёт её один раз."""
    for _ in range(2):
        found = model.objects.select_for_update().filter(**key).first()
        if found:
            return found
        try:
            with transaction.atomic():
                model.objects.create(**key)
        except IntegrityError:
            continue
    raise RuntimeError("material row is neither found nor created")


def _check_expected(number):
    if number is not None and (type(number) is not int or number < 0):
        raise ValidationError("ожидаемая версия: целое число от нуля")


def _match(row, expected):
    if expected is not None and expected != (row.current_version or 0):
        raise VersionConflict("material was changed")


def _switch(row, number):
    row.current_version = number
    row.save(update_fields=["current_version", "updated_at"])


def _move(article, place):
    changed = [field for field, value in place.items() if value is not None and value != getattr(article, field)]
    for field in changed:
        setattr(article, field, place[field])
    if changed:
        article.save(update_fields=changed)


def _name(label, value):
    if value is None:
        return None
    name = " ".join(value.split()) if isinstance(value, str) else None
    # isprintable отсекает нулевые, управляющие знаки и непарные суррогаты
    if name is None or len(name) > NAME_LIMIT or not name.isprintable():
        raise ValidationError(f"{label}: строка до {NAME_LIMIT} печатных знаков")
    return name


def _check(slug, markdown, checksum):
    if not isinstance(slug, str) or not SLUG.fullmatch(slug):
        raise ValidationError("slug: строчные латинские буквы, цифры и дефис, до 63 знаков")
    raw = check_text(markdown)
    if not isinstance(checksum, str) or not CHECKSUM.fullmatch(checksum):
        raise ValidationError("checksum: SHA-256 в нижнем регистре")
    if hashlib.sha256(raw).hexdigest() != checksum:
        raise ValidationError("checksum не совпал с текстом")
