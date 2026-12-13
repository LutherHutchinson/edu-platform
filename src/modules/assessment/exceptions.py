from shared.errors import AppError, Conflict, Forbidden, NotFound, ValidationError

__all__ = [
    "AppError",
    "Conflict",
    "CriteriaMissing",
    "Forbidden",
    "NotFound",
    "Unavailable",
    "ValidationError",
    "VersionConflict",
]


class CriteriaMissing(Conflict):
    """У версии задания ещё нет критериев: проверку можно запустить после их публикации."""


class Unavailable(AppError):
    code = "unavailable"


class VersionConflict(Conflict):
    code = "version_conflict"
