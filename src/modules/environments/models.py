from uuid import uuid4

from django.conf import settings
from django.db import models

from modules.environments.contracts import (
    CHECK_QUEUED,
    CHECK_STATUSES,
    ERROR_LIMIT,
    KINDS,
    ORIGINS,
    PRACTICE,
    PREPARING,
    PROVISIONING,
    SNAPSHOT,
    SNAPSHOT_STATUSES,
    STATUSES,
    TEMPLATE,
    TITLE_LIMIT,
    EnvironmentRef,
    SnapshotRef,
)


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
    title = models.CharField(max_length=TITLE_LIMIT, blank=True, db_default="")


class TemplateCheck(models.Model):
    """Результат пробной сборки; отдельно от шаблона, потому что шаблон не меняется."""

    template = models.OneToOneField(EnvironmentTemplate, on_delete=models.PROTECT, related_name="check_result")
    status = models.CharField(max_length=16, default=CHECK_QUEUED)
    # номер запуска входит в ключ операции, повторная проверка идёт новой операцией
    run = models.PositiveIntegerField(default=1)
    error = models.CharField(max_length=ERROR_LIMIT, blank=True)
    line = models.PositiveIntegerField(null=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=_in("status", CHECK_STATUSES), name="template_check_status_known")
        ]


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
    # только у песочницы: у студента по песочнице на каждую СУБД
    engine = models.CharField(max_length=32, null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["owner", "offering_uuid", "kind", "scope_uuid", "engine"],
                nulls_distinct=False,
                name="workspace_key_unique",
            ),
            models.CheckConstraint(
                condition=(models.Q(kind="sandbox", engine__isnull=False))
                | (~models.Q(kind="sandbox") & models.Q(engine__isnull=True)),
                name="workspace_engine_by_kind",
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
    # из какого снимка восстанавливать очищенную базу; пусто значит из шаблона
    archived_from = models.ForeignKey("Snapshot", null=True, on_delete=models.PROTECT, related_name="+")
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
    restored_from = models.ForeignKey("Snapshot", null=True, on_delete=models.PROTECT, related_name="+")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["environment", "number"], name="generation_number_unique"),
            models.CheckConstraint(condition=_in("origin", ORIGINS), name="generation_origin_known"),
            models.CheckConstraint(condition=models.Q(db_role=models.F("db_name")), name="generation_role_is_database"),
            models.CheckConstraint(
                condition=models.Q(origin=SNAPSHOT, restored_from__isnull=False)
                | (~models.Q(origin=SNAPSHOT) & models.Q(restored_from__isnull=True)),
                name="generation_snapshot_origin",
            ),
        ]


class Snapshot(models.Model):
    """Копия замороженной базы; строка создаётся до копирования, чтобы недостроенное можно было найти."""

    uuid = models.UUIDField(default=uuid4, unique=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    environment = models.ForeignKey(Environment, on_delete=models.PROTECT, related_name="snapshots")
    generation = models.PositiveIntegerField()
    # имя базы и роли-держателя; наружу не отдаётся
    db_name = models.CharField(max_length=63, unique=True)
    status = models.CharField(max_length=16, default=PREPARING)
    size = models.BigIntegerField(null=True)
    checksum = models.CharField(max_length=64, null=True)
    # токен заморозки, под которым снимок сделан: по нему повтор находит уже готовый
    token = models.UUIDField()

    class Meta:
        constraints = [
            models.CheckConstraint(condition=_in("status", SNAPSHOT_STATUSES), name="snapshot_status_known"),
            models.UniqueConstraint(
                fields=["environment", "token"],
                condition=~models.Q(status__in=("failed", "abandoned")),
                name="snapshot_token_unique",
            ),
            models.CheckConstraint(
                condition=~models.Q(status="ready") | models.Q(size__isnull=False), name="snapshot_ready_has_size"
            ),
        ]

    def to_ref(self):
        return SnapshotRef(self.uuid, self.generation, self.size, self.environment.uuid, self.checksum)


class EnvironmentCatalog(models.Model):
    """Таблицы и столбцы свежесозданной базы; отдельной записью, чтобы поколение оставалось неизменяемым."""

    created_at = models.DateTimeField(auto_now_add=True)
    generation = models.OneToOneField(EnvironmentGeneration, on_delete=models.PROTECT, related_name="catalog")
    tables = models.JSONField(default=dict)
