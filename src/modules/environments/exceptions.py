from shared.errors import AppError, Conflict, Forbidden, NotFound, ValidationError

__all__ = ["Busy", "Conflict", "Forbidden", "NotFound", "ValidationError", "Unavailable", "VersionConflict"]


class VersionConflict(Conflict):
    code = "version_conflict"


class Unavailable(AppError):
    code = "unavailable"


class Busy(Conflict):
    """Копию строит другой процесс: повторить позже, это не отказ."""

    code = "busy"
