from shared.errors import Conflict, Forbidden, NotFound, RateLimited, Unauthenticated, ValidationError

__all__ = [
    "Conflict",
    "Forbidden",
    "NotFound",
    "RateLimited",
    "Unauthenticated",
    "ValidationError",
    "VersionConflict",
]


class VersionConflict(Conflict):
    code = "version_conflict"
