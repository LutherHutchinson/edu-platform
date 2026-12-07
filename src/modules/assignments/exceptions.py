from shared.errors import AppError, Conflict, Forbidden, NotFound, ValidationError

__all__ = [
    "AttemptsExhausted",
    "Closed",
    "Conflict",
    "Forbidden",
    "IdempotencyMismatch",
    "NotFound",
    "TooLate",
    "Unavailable",
    "ValidationError",
    "VersionConflict",
]


class VersionConflict(Conflict):
    code = "version_conflict"


class Closed(Conflict):
    code = "closed"


class AttemptsExhausted(Conflict):
    code = "attempts_exhausted"


class TooLate(Conflict):
    code = "too_late"


class IdempotencyMismatch(Conflict):
    code = "idempotency_mismatch"


class Unavailable(AppError):
    code = "unavailable"
