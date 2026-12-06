from uuid import uuid4

from django.conf import settings
from django.db import models

from modules.environments.contracts import KINDS, ORIGINS, PRACTICE, PROVISIONING, STATUSES, TEMPLATE, EnvironmentRef


def _in(field, values):
    return models.Q(**{f"{field}__in": values})


class EnvironmentTemplate(models.Model):
    """Неизменяемый шаблон; init_script текстом до появления storage."""

    uuid = models.UUIDField(default=uuid4, unique=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    engine = models.CharField(max_length=32)
    engine_version = models.CharField(max_length=32)
    init_script = models.TextField()
    checksum = models.CharField(max_length=64)


class Workspace(models.Model):
    uuid = models.UUIDField(default=uuid4, unique=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, to_field="uuid", db_column="owner_uuid", on_delete=models.PROTECT, related_name="+"
    )
    offering_uuid = models.UUIDField()
    kind = models.CharField(max_length=16)
    # у песочницы пусто, у остальных задание, серия или запуск проверки
    scope_uuid = models.UUIDField(null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["owner", "offering_uuid", "kind", "scope_uuid"],
                nulls_distinct=False,
                name="workspace_key_unique",
            ),
            models.CheckConstraint(condition=_in("kind", KINDS), name="workspace_kind_known"),
            models.CheckConstraint(
                condition=(models.Q(kind="sandbox", scope_uuid__isnull=True))
                | (~models.Q(kind="sandbox") & models.Q(scope_uuid__isnull=False)),
                name="workspace_scope_by_kind",
            ),
        ]


class Environment(models.Model):
    uuid = models.UUIDField(default=uuid4, unique=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    version = models.PositiveIntegerField(default=1)
    workspace = models.OneToOneField(Workspace, on_delete=models.PROTECT, related_name="environment")
    template = models.ForeignKey(EnvironmentTemplate, on_delete=models.PROTECT, related_name="+")
    profile = models.CharField(max_length=16, default=PRACTICE)
    engine = models.CharField(max_length=32)
    engine_version = models.CharField(max_length=32)
    current_generation = models.PositiveIntegerField(default=1)
    status = models.CharField(max_length=16, default=PROVISIONING)
    last_activity_at = models.DateTimeField(null=True)
    # токен заморозки на время снимка: чужой токен заморозку не снимает
    frozen_by = models.UUIDField(null=True)
    frozen_at = models.DateTimeField(null=True)

    class Meta:
        constraints = [models.CheckConstraint(condition=_in("status", STATUSES), name="environment_status_known")]

    def to_ref(self):
        return EnvironmentRef(
            self.uuid,
            self.workspace.kind,
            self.profile,
            self.status,
            self.current_generation,
            self.engine,
            self.engine_version,
            self.frozen_by is not None,
        )


class EnvironmentGeneration(models.Model):
    # по нему операции находят поколение, имя базы в ключи операций не попадает
    uuid = models.UUIDField(default=uuid4, unique=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    environment = models.ForeignKey(Environment, on_delete=models.PROTECT, related_name="generations")
    number = models.PositiveIntegerField()
    # роль называется так же, как база
    db_name = models.CharField(max_length=63, unique=True)
    db_role = models.CharField(max_length=63)
    origin = models.CharField(max_length=16, default=TEMPLATE)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["environment", "number"], name="generation_number_unique"),
            models.CheckConstraint(condition=_in("origin", ORIGINS), name="generation_origin_known"),
            models.CheckConstraint(condition=models.Q(db_role=models.F("db_name")), name="generation_role_is_database"),
        ]
