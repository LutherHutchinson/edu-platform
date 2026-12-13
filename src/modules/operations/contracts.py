from dataclasses import dataclass
from uuid import UUID

QUEUED = "queued"
RUNNING = "running"
SUCCEEDED = "succeeded"
FAILED = "failed"
UNKNOWN = "unknown"
CANCELLED = "cancelled"
DONE = "done"
NOT_DONE = "not_done"
UNDETERMINED = "undetermined"
STATUSES = (QUEUED, RUNNING, SUCCEEDED, FAILED, UNKNOWN, CANCELLED)

# после стольких захватов обработчик сдаётся: воркер, гибнущий на операции, до except не доходит
# с запасом: пока ждут таймауты брошенной копии, набегает около 12 пустых захватов
MAX_DELIVERIES = 30
# столько раз за час доставка события может погубить процесс, дальше подписчиков не зовём
MAX_CRASHES = 5
# запусков за одну отправку: первый и повторы Celery
EVENT_ROUND = 6
# всего запусков потребителя на событие, дальше только ручной повтор
MAX_EVENT_ATTEMPTS = 5 * EVENT_ROUND


@dataclass(frozen=True)
class OperationRef:
    uuid: UUID
    kind: str
    key: str
    status: str
    attempts: int
    result_ref: str
    error_code: str


@dataclass(frozen=True)
class Event:
    type: str
    payload: dict


@dataclass(frozen=True)
class Outcome:
    """Итог сверки вида операции с внешним миром: сделано, не сделано или неясно."""

    state: str
    result_ref: str = ""
