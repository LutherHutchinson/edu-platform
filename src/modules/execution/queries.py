from modules.environments import queries as environments
from modules.execution import jobs
from modules.execution.contracts import OPEN_STATUSES
from modules.execution.runner import RunnerUnavailable, client


def get(actor, execution):
    """Незавершённый запуск сверяется с runner по execution_id; недоступность или 404 оставляют исход неизвестным."""
    job = jobs.own(actor, execution)
    if job.status in OPEN_STATUSES:
        _reconcile(actor, job)
    return jobs.to_ref(job)


def _reconcile(actor, job):
    target = environments.generation_target(actor, job.generation_id)
    try:
        reply = client(target.kind).state(str(job.uuid), target.db_name, target.generation)
    except RunnerUnavailable:
        return jobs.finish(job, "unknown")
    if reply.status == 200:
        return jobs.apply(job, reply.body)
    jobs.finish(job, "unknown")
