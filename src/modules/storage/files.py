"""Допустимые файлы и чтение с диска."""

import hashlib
from uuid import UUID

from django.conf import settings
from django.core.files.storage import storages

from modules.storage.exceptions import ChecksumMismatch, NotFound, ValidationError

NAME_LIMIT = 200
_OFFICE = "application/vnd.openxmlformats-officedocument."
# расширение: тип содержимого и начало файла; у текста сигнатуры нет
TYPES = {
    "pdf": ("application/pdf", b"%PDF-"),
    "png": ("image/png", b"\x89PNG\r\n\x1a\n"),
    "jpg": ("image/jpeg", b"\xff\xd8\xff"),
    "txt": ("text/plain", None),
    "sql": ("application/sql", None),
    "csv": ("text/csv", None),
    "docx": (_OFFICE + "wordprocessingml.document", b"PK\x03\x04"),
    "pptx": (_OFFICE + "presentationml.presentation", b"PK\x03\x04"),
    "xlsx": (_OFFICE + "spreadsheetml.sheet", b"PK\x03\x04"),
    "zip": ("application/zip", b"PK\x03\x04"),
}


def check_upload(name, size):
    plain = isinstance(name, str) and 0 < len(name) <= NAME_LIMIT and name.isprintable()
    if not plain or name.startswith(".") or "/" in name or "\\" in name or _extension(name) not in TYPES:
        raise ValidationError(f"имя файла без пути, до {NAME_LIMIT} знаков; типы: {', '.join(TYPES)}")
    if type(size) is not int or not 0 < size <= settings.FILES_MAX:
        raise ValidationError(f"размер файла: от 1 байта до {settings.FILES_MAX // 1024 // 1024} МБ")


def content_type(name, size, content):
    """Тип содержимого, если файл пришёл целиком и соответствует расширению."""
    if not isinstance(content, bytes) or len(content) != size:
        raise ValidationError("файл загружен не полностью")
    kind, head = TYPES[_extension(name)]
    # у текста кодировка любая, в том числе cp1251, но нулевых байтов нет
    if (b"\x00" in content) if head is None else not content.startswith(head):
        raise ValidationError("содержимое не соответствует расширению файла")
    return kind


def read(row):
    try:
        with storages["files"].open(row.key) as stored:
            content = stored.read()
    except FileNotFoundError:
        content = None
    if content is None or hashlib.sha256(content).hexdigest() != row.sha256:
        raise ChecksumMismatch("stored file does not match its checksum")
    return content


def as_uuid(value):
    if isinstance(value, UUID):
        return value
    try:
        return UUID(value)
    except (ValueError, TypeError, AttributeError):
        raise NotFound("file is not available") from None


def _extension(name):
    stem, dot, extension = name.rpartition(".")
    return extension.lower() if dot and stem else ""
