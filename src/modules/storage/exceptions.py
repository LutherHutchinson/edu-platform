from shared.errors import AppError, Forbidden, NotFound, ValidationError

__all__ = ["ChecksumMismatch", "Forbidden", "NotFound", "ValidationError"]


class ChecksumMismatch(AppError):
    code = "checksum_mismatch"

    def __init__(self, version):
        super().__init__("stored file does not match its checksum")
        # по нему вызывающий модуль записывает событие в аудит
        self.version = version
