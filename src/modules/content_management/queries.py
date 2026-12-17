import hashlib

from modules.content_management import contracts, package
from modules.content_management.contracts import PackageReport
from modules.content_management.exceptions import Forbidden, ValidationError
from modules.content_management.models import ContentRelease


def validate_package(actor, data, engines):
    """Разбор пакета без записи куда-либо; ошибки пакета идут в отчёте, а не исключением.

    Движки, которые платформа умеет собирать, передаёт вызывающий: зависимости от environments у модуля нет.
    """
    if actor.user_uuid is None or not (actor.mfa_passed and actor.has_role("content")):
        raise Forbidden("content role with MFA is required")
    if type(data) is not bytes:
        raise ValidationError("пакет должен быть байтами")
    if type(engines) is not tuple or not all(type(e) is str for e in engines):
        raise ValidationError("движки должны быть кортежем строк")
    digest = hashlib.sha256(data).hexdigest()
    errors, release, counts = package.check(data, contracts, engines)
    return PackageReport(not errors, tuple(errors), release, counts, digest)


def list_releases(actor, course):
    """Релизы курса от новых к старым; только для автора пакетов."""
    if actor.user_uuid is None or not (actor.mfa_passed and actor.has_role("content")):
        raise Forbidden("content role with MFA is required")
    rows = ContentRelease.objects.filter(course_uuid=course).order_by("-number")
    return tuple(row.to_ref() for row in rows)
