from shared.errors import Conflict, NotFound, ValidationError

__all__ = ["Conflict", "IdempotencyMismatch", "NotFound", "ValidationError"]


class IdempotencyMismatch(Conflict):
    code = "idempotency_mismatch"
