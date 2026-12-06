from shared.errors import Conflict, Forbidden, NotFound, ValidationError

__all__ = ["Conflict", "Forbidden", "NotFound", "ValidationError", "VersionConflict", "Closed", "AttemptsExhausted"]


class VersionConflict(Conflict):
    code = "version_conflict"


class Closed(Conflict):
    code = "closed"


class AttemptsExhausted(Conflict):
    code = "attempts_exhausted"
