import time
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

ROLES = ("teacher", "admin", "content", "transfer_officer")


@dataclass(frozen=True)
class Scope:
    type: str
    uuid: UUID


@dataclass(frozen=True)
class SessionData:
    user_uuid: UUID
    session_epoch: int
    mfa_passed: bool

    def to_session(self):
        """Ключи, по которым get_actor читает сессию; значения пригодны для JSON."""
        return {
            "user_uuid": str(self.user_uuid),
            "session_epoch": self.session_epoch,
            "mfa_passed": self.mfa_passed,
            # от этого времени веб-слой считает общий срок сессии
            "authenticated_at": int(time.time()),
        }


@dataclass(frozen=True)
class UserCard:
    uuid: UUID
    email: str
    full_name: str


@dataclass(frozen=True)
class ThrottleAttempt:
    ref: int


@dataclass(frozen=True)
class TotpEnrollment:
    secret: str
    uri: str


@dataclass(frozen=True)
class NewReset:
    uuid: UUID
    token: str
    expires_at: datetime
