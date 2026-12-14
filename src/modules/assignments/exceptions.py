from shared.errors import AppError, Conflict, Forbidden, NotFound, ValidationError

__all__ = [
    "AttemptsExhausted",
    "Closed",
    "Conflict",
    "Forbidden",
    "IdempotencyMismatch",
    "LateRunRiskChanged",
    "NotFound",
    "SessionOpen",
    "SubmissionPending",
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


class SessionOpen(Conflict):
    code = "session_open"


class SubmissionPending(Conflict):
    code = "submission_pending"


class LateRunRiskChanged(Conflict):
    def __init__(self, risk):
        super().__init__("the outcome of the run has changed")
        self.risk = risk


class TooLate(Conflict):
    code = "too_late"


class IdempotencyMismatch(Conflict):
    code = "idempotency_mismatch"


class Unavailable(AppError):
    code = "unavailable"
