"""Загрузка пакета контента из браузера (WORK-M1B-007); права и правила проверяют команды content_management."""

from modules.content_management import commands, contracts, queries
from modules.content_management.exceptions import Conflict, PackageRejected
from modules.courses import queries as courses
from modules.environments.contracts import PROVISIONED_ENGINES


def page(actor, course):
    releases = queries.list_releases(actor, course)
    return {
        "course": courses.get_course(actor, course),
        "releases": releases,
        "active": next((r for r in releases if r.active), None),
    }


def read(upload):
    """Тело файла с жёстким пределом: больше не читаем, проверка назовёт это сама."""
    return None if upload is None else upload.read(contracts.MAX_ARCHIVE + 1)


def publish(actor, course, data):
    """Возвращает (номер, был ли пакет уже опубликован); ошибки пакета идут исключением PackageRejected."""
    before = {r.uuid for r in queries.list_releases(actor, course)}
    ref = commands.publish_package(actor, course, data, PROVISIONED_ENGINES)
    return ref.number, ref.uuid in before


def report(err):
    """Ошибки пакета для шаблона и признак обрезанного отчёта."""
    errors = err.report.errors
    return {"errors": errors, "capped": len(errors) >= contracts.MAX_ERRORS}


__all__ = ["Conflict", "PackageRejected", "page", "publish", "read", "report"]
