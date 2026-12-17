from django.db.models import Q
from django.utils import timezone

from modules.environments import queries as environments
from modules.execution import jobs, sessions
from modules.execution.contracts import OPEN, OPEN_STATUSES
from modules.execution.exceptions import Forbidden
from modules.execution.models import ExecutionJob, SQLSession
from modules.execution.routing import EngineRefused
from modules.execution.runner import RunnerUnavailable, client


def get(actor, execution):
    """Незавершённый запуск сверяется с runner по execution_id; недоступность или 404 оставляют исход неизвестным."""
    job = jobs.own(actor, execution)
    if job.status in OPEN_STATUSES:
        _reconcile(actor, job)
    return jobs.to_ref(job)


def current_session(actor, environment, expected_generation):
    """Ещё живая по сроку сессия владельца в этом поколении или None."""
    target = environments.target(actor, environment, expected_generation)
    sess = (
        SQLSession.objects.filter(
            actor_id=actor.user_uuid, generation_id=target.generation_uuid, status=OPEN, expires_at__gt=timezone.now()
        )
        .order_by("-expires_at")
        .first()
    )
    return sessions.ref(sess) if sess else None


def has_runs(actor, environment, expected_generation):
    """Был ли в этом поколении хоть один запуск владельца."""
    target = environments.target(actor, environment, expected_generation)
    return ExecutionJob.objects.filter(actor_id=actor.user_uuid, generation_id=target.generation_uuid).exists()


def key_is_used(actor, idempotency_key):
    """Запуск с этим ключом уже был: новый под ним не начнётся."""
    return ExecutionJob.objects.filter(actor_id=actor.user_uuid, idempotency_key=idempotency_key).exists()


def ran_since(actor, generation, moment):
    """Был ли в поколении запуск после moment; без moment любой. Незавершённый к этому времени тоже считается."""
    if actor.user_uuid is not None or not actor.has_role("service"):
        raise Forbidden("the query belongs to the scheduler")
    jobs_in = ExecutionJob.objects.filter(generation_id=generation)
    if moment is not None:
        jobs_in = jobs_in.filter(Q(created_at__gt=moment) | Q(updated_at__gt=moment))
    return jobs_in.exists()


def _reconcile(actor, job):
    target = environments.generation_target(actor, job.generation_id)
    try:
        runner = client(target.kind, target.engine, target.engine_version)
        reply = runner.state(str(job.uuid), target.db_name, target.generation)
    except (RunnerUnavailable, EngineRefused):
        return jobs.finish(job, "unknown")
    if reply.status == 200:
        return jobs.apply(job, reply.body)
    jobs.finish(job, "unknown")
