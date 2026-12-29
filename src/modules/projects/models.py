from uuid import uuid4

from django.db import models

from modules.projects.contracts import (
    CONTEXTS,
    MAX_POSITION,
    ChangeRef,
    CheckpointRef,
    ClosureRef,
    ProjectRef,
    StageRef,
    SubmissionRef,
    TopicRef,
)


class ProjectTopic(models.Model):
    uuid = models.UUIDField(default=uuid4, unique=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    offering_uuid = models.UUIDField()
    title = models.CharField(max_length=200)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["offering_uuid", "title"], name="projects_topic_once")]

    def to_ref(self):
        return TopicRef(self.uuid, self.offering_uuid, self.title)


class ProjectStage(models.Model):
    uuid = models.UUIDField(default=uuid4, unique=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    offering_uuid = models.UUIDField()
    position = models.PositiveSmallIntegerField()
    title = models.CharField(max_length=200)
    due_at = models.DateTimeField(null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["offering_uuid", "position"], name="projects_stage_position_once"),
            models.CheckConstraint(
                condition=models.Q(position__gte=1, position__lte=MAX_POSITION), name="projects_stage_position_range"
            ),
        ]

    def to_ref(self):
        return StageRef(self.uuid, self.offering_uuid, self.position, self.title, self.due_at)


class Project(models.Model):
    """Один на зачисление; меняются только тема и контекст."""

    uuid = models.UUIDField(default=uuid4, unique=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    enrollment_uuid = models.UUIDField(unique=True)
    offering_uuid = models.UUIDField()
    user_uuid = models.UUIDField()
    topic = models.ForeignKey(ProjectTopic, null=True, on_delete=models.PROTECT, related_name="+")
    topic_confirmed = models.BooleanField(default=False)
    context = models.CharField(max_length=20, null=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(context__isnull=True) | models.Q(context__in=CONTEXTS), name="projects_context_known"
            ),
            models.CheckConstraint(
                condition=models.Q(topic_confirmed=False) | models.Q(topic__isnull=False),
                name="projects_confirmed_has_topic",
            ),
        ]

    def to_ref(self):
        return ProjectRef(
            self.uuid, self.offering_uuid, self.user_uuid, self.topic.uuid if self.topic else None,
            self.topic_confirmed, self.context,
        )  # fmt: skip


class ProjectContextChange(models.Model):
    """История смен контекста, только дописывается."""

    created_at = models.DateTimeField(auto_now_add=True)
    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="changes")
    context_from = models.CharField(max_length=20, null=True)
    context_to = models.CharField(max_length=20)
    reason = models.CharField(max_length=500)
    actor_uuid = models.UUIDField()

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(context_to__in=CONTEXTS), name="projects_change_to_known"),
            models.CheckConstraint(
                condition=models.Q(context_from__isnull=True) | models.Q(context_from__in=CONTEXTS),
                name="projects_change_from_known",
            ),
            models.CheckConstraint(condition=~models.Q(reason=""), name="projects_change_reason_filled"),
        ]

    def to_ref(self):
        return ChangeRef(self.context_from, self.context_to, self.reason, self.actor_uuid, self.created_at)


class ProjectCheckpoint(models.Model):
    """Контрольная точка: ссылка на снимок среды, только дописывается."""

    uuid = models.UUIDField(default=uuid4, unique=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="checkpoints")
    snapshot_uuid = models.UUIDField(unique=True)
    generation = models.PositiveIntegerField()
    size = models.BigIntegerField()
    label = models.CharField(max_length=100)
    actor_uuid = models.UUIDField()
    # заполнен у точки, сделанной платформой перед закрытием этапа
    stage = models.ForeignKey(ProjectStage, on_delete=models.PROTECT, null=True, related_name="+")

    class Meta:
        constraints = [models.UniqueConstraint(fields=["project", "stage"], name="projects_closing_checkpoint_once")]

    def to_ref(self):
        stage = self.stage.uuid if self.stage else None
        return CheckpointRef(
            self.uuid, self.project.uuid, self.label, self.generation, self.size, self.created_at, stage
        )  # fmt: skip


class StageSubmission(models.Model):
    """Сдача этапа: снимок среды и заметка, неизменяемая; одна на этап проекта."""

    uuid = models.UUIDField(default=uuid4, unique=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="submissions")
    stage = models.ForeignKey(ProjectStage, on_delete=models.PROTECT, related_name="+")
    snapshot_uuid = models.UUIDField(unique=True)
    generation = models.PositiveIntegerField()
    size = models.BigIntegerField()
    checksum = models.CharField(max_length=64, null=True)
    note = models.CharField(max_length=2000, blank=True)
    actor_uuid = models.UUIDField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=["project", "stage"], name="projects_submission_once")]

    def to_ref(self):
        return SubmissionRef(
            self.uuid, self.project.uuid, self.stage.uuid, self.snapshot_uuid, self.generation, self.size,
            self.note, self.created_at, self.checksum,
        )  # fmt: skip


class StageClosure(models.Model):
    """Закрытие этапа преподавателем для проекта; оценки не затрагивает."""

    uuid = models.UUIDField(default=uuid4, unique=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="closures")
    stage = models.ForeignKey(ProjectStage, on_delete=models.PROTECT, related_name="+")
    actor_uuid = models.UUIDField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=["project", "stage"], name="projects_closure_once")]

    def to_ref(self):
        return ClosureRef(self.uuid, self.project.uuid, self.stage.uuid, self.actor_uuid, self.created_at)
