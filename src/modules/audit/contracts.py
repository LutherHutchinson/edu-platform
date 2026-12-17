from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

# события учётной записи, свои пользователь читает без роли
USER = "user"
ENVIRONMENT = "environment"
EXECUTION = "execution"
SQL_SESSION = "sql_session"
ASSIGNMENT = "assignment"
LATE_POLICY = "late_policy"
ATTEMPT = "attempt"
CRITERIA_VERSION = "criteria_version"
GRADE = "grade"
ASSESSMENT_RUN = "assessment_run"
LECTURE = "lecture"
ARTICLE = "article"
ENVIRONMENT_TEMPLATE = "environment_template"
FILE = "file"
COURSE = "course"
CONTENT_RELEASE = "content_release"


@dataclass(frozen=True)
class ObjectRef:
    type: str
    uuid: UUID


@dataclass(frozen=True)
class AuditRecord:
    uuid: UUID
    actor_uuid: UUID | None
    action: str
    object: ObjectRef
    reason: str
    data: Mapping
    occurred_at: datetime


PROJECT = "project"
PROJECT_TOPIC = "project_topic"
PROJECT_STAGE = "project_stage"
