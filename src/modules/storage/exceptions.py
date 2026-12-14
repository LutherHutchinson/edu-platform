from shared.errors import AppError, Forbidden, NotFound, ValidationError

__all__ = ["ChecksumMismatch", "Forbidden", "NotFound", "ValidationError"]


class ChecksumMismatch(AppError):
    code = "checksum_mismatch"
