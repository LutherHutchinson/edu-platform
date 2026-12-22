from contextlib import suppress
from uuid import uuid4

from django.db import IntegrityError, transaction

from modules.audit import commands as audit
from modules.audit.contracts import PROJECT, PROJECT_STAGE, PROJECT_TOPIC, ObjectRef
from modules.environments import commands as environments
from modules.environments import queries as environments_queries
from modules.projects import access, checks, contracts
from modules.projects.contracts import CONTEXTS, LABEL_LIMIT, NOTE_LIMIT, REASON_LIMIT, TITLE_LIMIT
from modules.projects.exceptions import Conflict, Forbidden, NotFound, ValidationError
from modules.projects.models import (
    Project,
    ProjectCheckpoint,
    ProjectContextChange,
    ProjectStage,
    ProjectTopic,
    StageClosure,
    StageSubmission,
)
from shared.actor import ActorContext
from shared.errors import AppError


def open_project(actor, offering):
    """Проект на зачисление студента; повтор и две вкладки возвращают тот же."""
    checks.uuid(offering)
    enrollment = access.student_enrollment(actor, offering)
    with transaction.atomic():
        row = Project.objects.filter(enrollment_uuid=enrollment).first()
        if row is None:
            try:
                with transaction.atomic():
                    row = Project.objects.create(
                        enrollment_uuid=enrollment, offering_uuid=offering, user_uuid=actor.user_uuid
                    )
            except IntegrityError:
                return Project.objects.get(enrollment_uuid=enrollment).to_ref()
            data = {"offering_uuid": str(offering)}
            audit.record(actor, "project.opened", ObjectRef(PROJECT, row.uuid), "открытие проекта", data)
    return row.to_ref()


def add_topic(actor, offering, title):
    checks.uuid(offering)
    access.require_teaching(actor, offering)
    title = checks.text("название темы", title, TITLE_LIMIT)
    with transaction.atomic():
        row = ProjectTopic.objects.filter(offering_uuid=offering, title=title).first()
        if row is None:
            try:
                with transaction.atomic():
                    row = ProjectTopic.objects.create(offering_uuid=offering, title=title)
            except IntegrityError:
                return ProjectTopic.objects.get(offering_uuid=offering, title=title).to_ref()
            data = {"offering_uuid": str(offering)}
            audit.record(actor, "project.topic_added", ObjectRef(PROJECT_TOPIC, row.uuid), "новая тема", data)
    return row.to_ref()


def add_stage(actor, offering, position, title, due_at):
    checks.uuid(offering)
    access.require_teaching(actor, offering)
    position = checks.position(position)
    title = checks.text("название этапа", title, TITLE_LIMIT)
    checks.due(due_at)
    with transaction.atomic():
        try:
            with transaction.atomic():
                row = ProjectStage.objects.create(offering_uuid=offering, position=position, title=title, due_at=due_at)
        except IntegrityError as err:
            raise Conflict("stage position is taken") from err
        data = {"offering_uuid": str(offering), "position": position}
        audit.record(actor, "project.stage_added", ObjectRef(PROJECT_STAGE, row.uuid), "новый этап", data)
    return row.to_ref()


def choose_topic(actor, project, topic):
    """Студент выбирает тему своего потока, пока преподаватель её не подтвердил."""
    checks.uuid(project)
    checks.uuid(topic)
    if actor.user_uuid is None:
        raise Forbidden("sign in first")
    with transaction.atomic():
        row = Project.objects.select_for_update().filter(uuid=project, user_uuid=actor.user_uuid).first()
        if row is None:
            raise NotFound("project is not available")
        access.student_enrollment(actor, row.offering_uuid)
        found = ProjectTopic.objects.filter(uuid=topic, offering_uuid=row.offering_uuid).first()
        if found is None:
            raise NotFound("topic is not available")
        if row.topic_confirmed:
            raise Conflict("topic is already confirmed")
        row.topic = found
        row.save(update_fields=["topic", "updated_at"])
        data = {"topic_uuid": str(found.uuid)}
        audit.record(actor, "project.topic_chosen", ObjectRef(PROJECT, row.uuid), "выбор темы", data)
    return row.to_ref()


def confirm_topic(actor, project):
    checks.uuid(project)
    with transaction.atomic():
        row = access.area_project(actor, project, lock=True)
        if row.topic_id is None:
            raise ValidationError("тема ещё не выбрана")
        if not row.topic_confirmed:
            row.topic_confirmed = True
            row.save(update_fields=["topic_confirmed", "updated_at"])
            data = {"topic_uuid": str(row.topic.uuid)}
            audit.record(actor, "project.topic_confirmed", ObjectRef(PROJECT, row.uuid), "подтверждение темы", data)
    return row.to_ref()


def assign_context(actor, project, context, reason):
    """Назначает и меняет контекст только преподаватель из области студента, причина обязательна."""
    checks.uuid(project)
    if type(context) is not str or context not in CONTEXTS:
        raise ValidationError(f"контекст: один из {', '.join(CONTEXTS)}")
    reason = checks.text("причина", reason, REASON_LIMIT)
    with transaction.atomic():
        row = access.area_project(actor, project, lock=True)
        if row.context == context:
            raise ValidationError("этот контекст уже назначен")
        ProjectContextChange.objects.create(
            project=row, context_from=row.context, context_to=context, reason=reason, actor_uuid=actor.user_uuid
        )
        data = {"context_from": row.context, "context_to": context}
        row.context = context
        row.save(update_fields=["context", "updated_at"])
        audit.record(actor, "project.context_changed", ObjectRef(PROJECT, row.uuid), reason, data)
    return row.to_ref()


def hold_project(actor, project):
    """Держит свой проект до конца транзакции вызывающего, чтобы вторая вкладка дождалась первой."""
    checks.uuid(project)
    if actor.user_uuid is None:
        raise Forbidden("sign in first")
    row = Project.objects.select_for_update().filter(uuid=project, user_uuid=actor.user_uuid).first()
    if row is None:
        raise NotFound("project is not available")
    access.student_enrollment(actor, row.offering_uuid)


def open_environment(actor, project, engine):
    """Постоянная среда проекта для владельца с активным зачислением."""
    checks.uuid(project)
    if actor.user_uuid is None:
        raise Forbidden("sign in first")
    row = Project.objects.filter(uuid=project, user_uuid=actor.user_uuid).first()
    if row is None:
        raise NotFound("project is not available")
    access.student_enrollment(actor, row.offering_uuid)
    return environments.open_project_environment(actor, row.offering_uuid, row.uuid, engine)


def create_checkpoint(actor, project, label):
    """Снимок среды проекта: заморозка, копия, разморозка; на время копирования среда недоступна."""
    checks.uuid(project)
    label = checks.text("подпись", label, LABEL_LIMIT)
    row, env = _own_project_environment(actor, project)
    _check_room(row)
    token = uuid4()
    try:
        environments.freeze(actor, env.uuid, env.generation, token)
        # предел проверяем под заморозкой: вторая вкладка сюда не попадёт, пока не освободится первая
        _check_room(row)
        point = _checkpoint(actor, row, environments.snapshot(actor, env.uuid, token), label)
    finally:
        environments.unfreeze(actor, env.uuid, token)
    return point.to_ref()


def _checkpoint(actor, row, snap, label, stage=None):
    with transaction.atomic():
        point = ProjectCheckpoint.objects.create(
            project=row, snapshot_uuid=snap.uuid, generation=snap.generation, size=snap.size,
            label=label, actor_uuid=actor.user_uuid, stage=stage,
        )  # fmt: skip
        data = {"checkpoint_uuid": str(point.uuid), "generation": snap.generation}
        audit.record(actor, "project.checkpoint_created", ObjectRef(PROJECT, row.uuid), "контрольная точка", data)
    return point


def restore_checkpoint(actor, project, checkpoint):
    """Новое поколение среды из точки; точка остаётся и годится для повторного восстановления."""
    checks.uuid(project)
    checks.uuid(checkpoint)
    row, env = _own_project_environment(actor, project)
    point = ProjectCheckpoint.objects.filter(uuid=checkpoint, project=row).first()
    if point is None:
        raise NotFound("checkpoint is not available")
    moved = environments.restore_project(actor, env.uuid, point.snapshot_uuid)
    with transaction.atomic():
        data = {"checkpoint_uuid": str(point.uuid), "generation": moved.generation}
        audit.record(actor, "project.checkpoint_restored", ObjectRef(PROJECT, row.uuid), "восстановление", data)
    return moved


def submit_stage(actor, project, stage, note):
    """Сдача этапа: снимок среды и заметка; повтор и вторая вкладка возвращают ту же сдачу."""
    checks.uuid(project)
    checks.uuid(stage)
    note = checks.note(note, NOTE_LIMIT)
    row, env = _own_project_environment(actor, project)
    stage_row = ProjectStage.objects.filter(uuid=stage, offering_uuid=row.offering_uuid).first()
    if stage_row is None:
        raise NotFound("stage is not available")
    # повтор и закрытый этап отвечают без заморозки: база студента не простаивает зря
    done = _submission(row, stage_row)
    if done is not None:
        return done.to_ref()
    _require_open(row, stage_row)
    token = uuid4()
    try:
        environments.freeze(actor, env.uuid, env.generation, token)
        # под заморозкой вторая вкладка уже не снимает лишнюю копию
        done = _submission(row, stage_row)
        if done is not None:
            return done.to_ref()
        snap = environments.snapshot(actor, env.uuid, token)
        sub = _record_submission(actor, row, stage_row, snap, note)
        if sub is None:
            raise Conflict("stage is closed")
    finally:
        environments.unfreeze(actor, env.uuid, token)
    return sub.to_ref()


def _record_submission(actor, row, stage_row, snap, note):
    """Сдача из готового снимка; None, если этап закрыли во время копирования."""
    with transaction.atomic():
        Project.objects.select_for_update().get(pk=row.pk)
        if _closed(row, stage_row):
            # работа студента не пропадает, она остаётся точкой закрытия
            if not _closing_point(row, stage_row):
                _checkpoint(actor, row, snap, _closing_label(stage_row), stage_row)
            return None
        try:
            with transaction.atomic():
                sub = StageSubmission.objects.create(
                    project=row, stage=stage_row, snapshot_uuid=snap.uuid, generation=snap.generation,
                    size=snap.size, checksum=snap.checksum, note=note, actor_uuid=actor.user_uuid,
                )  # fmt: skip
        except IntegrityError:
            # заморозка протухла и вторая вкладка успела раньше
            return _submission(row, stage_row)
        data = {"stage_uuid": str(stage_row.uuid), "generation": snap.generation}
        audit.record(actor, "project.stage_submitted", ObjectRef(PROJECT, row.uuid), "сдача этапа", data)
    return sub


def close_stage(actor, project, stage):
    """Закрытие этапа для проекта студента из области преподавателя; оценку не пишет и не меняет."""
    checks.uuid(project)
    checks.uuid(stage)
    row = access.area_project(actor, project)
    stage_row = ProjectStage.objects.filter(uuid=stage, offering_uuid=row.offering_uuid).first()
    if stage_row is None:
        raise NotFound("stage is not available")
    if not _closed(row, stage_row) and _submission(row, stage_row) is None:
        _save_before_closing(actor, row, stage_row)
    with transaction.atomic():
        # за время копирования студента могли перевести в чужую группу
        row = access.area_project(actor, project, lock=True)
        found = StageClosure.objects.filter(project=row, stage=stage_row).first()
        if found is None:
            found = StageClosure.objects.create(project=row, stage=stage_row, actor_uuid=actor.user_uuid)
            data = {"stage_uuid": str(stage_row.uuid)}
            audit.record(actor, "project.stage_closed", ObjectRef(PROJECT, row.uuid), "закрытие этапа", data)
    return found.to_ref()


def _save_before_closing(actor, row, stage_row):
    """Точка перед закрытием без сдачи; отказ закрытию не мешает, иначе его блокировала бы занятая база студента."""
    # команды среды разрешены только её владельцу
    owner = ActorContext(user_uuid=row.user_uuid, correlation_id=actor.correlation_id)
    env = environments_queries.find_project(owner, row.uuid)
    if env is None:
        _skip_checkpoint(actor, row, stage_row, "no_environment")
        return
    token = uuid4()
    try:
        environments.freeze(owner, env.uuid, env.generation, token)
        # под заморозкой видно, что успели сделать сдача или вторая вкладка
        if _closed(row, stage_row) or _submission(row, stage_row) or _closing_point(row, stage_row):
            return
        snap = environments.snapshot(owner, env.uuid, token)
        _checkpoint(actor, row, snap, _closing_label(stage_row), stage_row)
    except IntegrityError:
        # заморозка протухла и вторая вкладка сохранила точку раньше
        return
    except AppError as err:
        _skip_checkpoint(actor, row, stage_row, err.code)
    finally:
        # заморозку, которую снять не удалось, позже уберёт recover
        with suppress(AppError):
            environments.unfreeze(owner, env.uuid, token)


def _closing_label(stage_row):
    return f"Перед закрытием этапа {stage_row.position}"


def _closing_point(row, stage_row):
    return ProjectCheckpoint.objects.filter(project=row, stage=stage_row).exists()


def _skip_checkpoint(actor, row, stage_row, reason):
    with transaction.atomic():
        data = {"stage_uuid": str(stage_row.uuid), "reason": reason}
        audit.record(actor, "project.closing_checkpoint_skipped", ObjectRef(PROJECT, row.uuid), "без точки", data)


def _submission(row, stage_row):
    return StageSubmission.objects.filter(project=row, stage=stage_row).select_related("project", "stage").first()


def _closed(row, stage_row):
    return StageClosure.objects.filter(project=row, stage=stage_row).exists()


def _require_open(row, stage_row):
    if _closed(row, stage_row):
        raise Conflict("stage is closed")


def _own_project_environment(actor, project):
    if actor.user_uuid is None:
        raise Forbidden("sign in first")
    row = Project.objects.filter(uuid=project, user_uuid=actor.user_uuid).first()
    if row is None:
        raise NotFound("project is not available")
    access.student_enrollment(actor, row.offering_uuid)
    env = environments_queries.find_project(actor, row.uuid)
    if env is None:
        raise NotFound("environment is not opened")
    return row, env


def _check_room(row):
    # точки перед закрытием этапов сделал не студент, его предел они не занимают
    if ProjectCheckpoint.objects.filter(project=row, stage=None).count() >= contracts.CHECKPOINT_LIMIT:
        raise Conflict("too many checkpoints")
