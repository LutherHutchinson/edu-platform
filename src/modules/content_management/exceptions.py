from modules.content_management.contracts import PackageReport
from shared.errors import Conflict, Forbidden, NotFound, ValidationError

__all__ = ["Conflict", "Forbidden", "NotFound", "PackageRejected", "ValidationError"]


class PackageRejected(ValidationError):
    """Пакет не прошёл проверку; отчёт нужен вызывающему, чтобы показать ошибки с путями."""

    def __init__(self, report: PackageReport):
        super().__init__("package is invalid")
        self.report = report
