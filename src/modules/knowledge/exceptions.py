from shared.errors import Conflict, Forbidden, NotFound, ValidationError

__all__ = ["Conflict", "Forbidden", "NotFound", "ValidationError", "VersionConflict"]


class VersionConflict(Conflict):
    code = "version_conflict"
