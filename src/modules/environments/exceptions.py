from shared.errors import AppError, Conflict, Forbidden, NotFound, ValidationError

__all__ = ["Conflict", "Forbidden", "NotFound", "ValidationError", "Unavailable", "VersionConflict"]


class VersionConflict(Conflict):
    code = "version_conflict"


class Unavailable(AppError):
    code = "unavailable"
