from dataclasses import dataclass
from uuid import UUID

QUEUED = "queued"
RUNNING = "running"
SUCCEEDED = "succeeded"
FAILED = "failed"
UNKNOWN = "unknown"
CANCELLED = "cancelled"
STATUSES = (QUEUED, RUNNING, SUCCEEDED, FAILED, UNKNOWN, CANCELLED)


@dataclass(frozen=True)
class OperationRef:
    uuid: UUID
    kind: str
    status: str
    attempts: int
    result_ref: str
    error_code: str


@dataclass(frozen=True)
class Event:
    type: str
    payload: dict
