from dataclasses import dataclass
from uuid import UUID

INTERACTIVE = "interactive"
ASSESSMENT = "assessment"
PURPOSES = (INTERACTIVE, ASSESSMENT)

ACCEPTED = "accepted"
RUNNING = "running"
SUCCEEDED = "succeeded"
SQL_ERROR = "sql_error"
INFRA_ERROR = "infra_error"
CANCELLED = "cancelled"
UNKNOWN = "unknown"
JOB_STATUSES = (ACCEPTED, RUNNING, SUCCEEDED, SQL_ERROR, INFRA_ERROR, CANCELLED, UNKNOWN)

OPEN = "open"
CLOSED = "closed"
EXPIRED = "expired"
LOST = "lost"
SESSION_STATUSES = (OPEN, CLOSED, EXPIRED, LOST)

FINAL = (SUCCEEDED, SQL_ERROR, INFRA_ERROR, CANCELLED)
# unknown сверяется с runner, пока тот не назовёт исход
OPEN_STATUSES = (ACCEPTED, RUNNING, UNKNOWN)

KEY_LIMIT = 128
# меньше предела тела запроса runner (1 МБ): JSON раздувает управляющие символы
SQL_LIMIT = 100_000


def input_error(sql, key):
    """Почему запуск с таким вводом не примут, или None: вызывающему это нужно до необратимых действий."""
    if not isinstance(sql, str) or not sql.strip() or "\x00" in sql:
        return "sql is required"
    if len(sql.encode()) > SQL_LIMIT:
        return "sql is too long"
    if not isinstance(key, str) or not key.strip() or "\x00" in key or len(key) > KEY_LIMIT:
        return "idempotency key is required"
    return None


@dataclass(frozen=True)
class ResultRef:
    columns: list
    rows: list
    row_count: int
    truncated: bool
    error_code: str
    error_message: str


@dataclass(frozen=True)
class ExecutionRef:
    uuid: UUID
    status: str
    result: ResultRef | None


@dataclass(frozen=True)
class SessionRef:
    uuid: UUID
    status: str
