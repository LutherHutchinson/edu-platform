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
