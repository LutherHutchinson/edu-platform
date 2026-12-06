from shared.errors import Conflict, NotFound, ValidationError

__all__ = ["Conflict", "HandlerFailed", "IdempotencyMismatch", "NotFound", "ValidationError"]


class IdempotencyMismatch(Conflict):
    code = "idempotency_mismatch"


class HandlerFailed(Exception):
    """Обработчик вида сообщает, что эффекта точно не было: операция получает failed, а не unknown."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code
