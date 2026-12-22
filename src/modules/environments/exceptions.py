from shared.errors import AppError, Conflict, Forbidden, NotFound, ValidationError

__all__ = [
    "Busy",
    "Conflict",
    "Forbidden",
    "NotFound",
    "SessionOpen",
    "SnapshotDamaged",
    "ValidationError",
    "Unavailable",
    "VersionConflict",
]


class VersionConflict(Conflict):
    code = "version_conflict"


class Unavailable(AppError):
    code = "unavailable"


class Busy(Conflict):
    """Копию строит другой процесс: повторить позже, это не отказ."""

    code = "busy"


class SessionOpen(Conflict):
    """В базе среды незавершённая транзакция студента: платформа её не трогает."""

    code = "session_open"


class SnapshotDamaged(Conflict):
    """Базы снимка нет или её содержимое не совпало с записанной суммой."""

    code = "snapshot_damaged"
