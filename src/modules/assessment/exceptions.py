from shared.errors import AppError, Conflict, Forbidden, NotFound, ValidationError

__all__ = ["AppError", "Conflict", "Forbidden", "NotFound", "ValidationError", "VersionConflict"]


class VersionConflict(Conflict):
    code = "version_conflict"
