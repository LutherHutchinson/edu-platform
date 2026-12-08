from shared.errors import AppError, Conflict, Forbidden, NotFound, ValidationError

__all__ = ["AppError", "Conflict", "Forbidden", "NotFound", "Unavailable", "ValidationError", "VersionConflict"]


class Unavailable(AppError):
    code = "unavailable"


class VersionConflict(Conflict):
    code = "version_conflict"
