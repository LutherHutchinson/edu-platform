from dataclasses import dataclass
from uuid import UUID


@dataclass(frozen=True)
class Role:
    name: str
    scope_type: str | None = None
    scope_uuid: UUID | None = None


@dataclass(frozen=True)
class ActorContext:
    """Строится сервером из сессии; user_uuid пуст у гостя и служебных команд."""

    user_uuid: UUID | None
    correlation_id: UUID
    roles: tuple[Role, ...] = ()
    session_epoch: int | None = None
    mfa_passed: bool = False
    client_addr: str | None = None

    @property
    def is_admin(self):
        """Права администратора даёт только роль admin без области."""
        return any(role.name == "admin" and role.scope_type is None for role in self.roles)

    def has_role(self, name):
        return any(role.name == name for role in self.roles)
