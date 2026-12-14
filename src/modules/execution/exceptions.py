from modules.environments.exceptions import VersionConflict
from shared.errors import AppError, Conflict, Forbidden, NotFound, RateLimited, ValidationError

__all__ = [
    "Conflict",
    "Forbidden",
    "IdempotencyMismatch",
    "NotFound",
    "RateLimited",
    "SessionGone",
    "Unavailable",
    "ValidationError",
    "VersionConflict",
]


class IdempotencyMismatch(Conflict):
    code = "idempotency_mismatch"


class Unavailable(AppError):
    code = "unavailable"


class SessionGone(Conflict):
    """Сессии больше нет: незавершённая в ней транзакция отменена."""

    code = "session_gone"
