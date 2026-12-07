"""Общие помощники тестов отправки: среды на настоящем кластере и подмена сбоев."""

from datetime import timedelta
from uuid import uuid4

from assignment_support import attempt_setup
from cluster_support import SCRIPT, connect_as, db_of, run_provision
from django.utils import timezone
from env_support import make_template

from modules.assignments import commands
from modules.courses import commands as courses
from modules.courses.contracts import DeadlineScope
from modules.environments import commands as env_commands
from modules.environments import queries as environments
from modules.environments.models import Snapshot
from modules.operations import worker
from modules.operations.models import Operation, OutboxMessage


def ready_attempt(answers=(("main", "SELECT 1"),)):
    env = attempt_setup(template=make_template(SCRIPT))
    ref = commands.start_attempt(env.student, env.offering.uuid, env.assignment.uuid)
    box = environments.get(env.student, ref.environment_uuid)
    run_provision(box, 1)
    for slot, text in answers:
        commands.save_answer(env.student, ref.uuid, slot, text, None)
    return env, ref, box


def student_sql(db, *statements):
    with connect_as(db, autocommit=True) as conn:
        out = None
        for text in statements:
            cur = conn.execute(text)
            out = cur.fetchall() if cur.description else out
        return out


def accept(env, ref, revision=1, key="key-1"):
    return commands.accept_submit(env.student, ref.uuid, revision, key)


def run(op):
    worker.execute(op.uuid)
    return Operation.objects.get(uuid=op.uuid)


def copy_of_snapshot(env):
    snap = Snapshot.objects.get(status="ready")
    ref = env_commands.create_check_copy(env.student, snap.uuid, uuid4())
    run_provision(ref, 1)
    return db_of(ref)


def set_due(env, due, user=None, number=None):
    scope = DeadlineScope(env.offering.uuid, env.offering.group_uuids[0], user)
    return courses.set_deadline(env.teacher, scope, env.assignment.uuid, due, None, "срок", number)


def hours(n):
    return timezone.now() + timedelta(hours=n)


def accepted_events():
    return OutboxMessage.objects.filter(type="SubmissionAccepted")


def fail_times(monkeypatch, target, name, times, error):
    """Первые `times` вызовов падают с ошибкой, дальше работает настоящая функция."""
    real = getattr(target, name)
    calls = []

    def wrapper(*args, **kwargs):
        if len(calls) < times:
            calls.append(1)
            raise error
        return real(*args, **kwargs)

    monkeypatch.setattr(target, name, wrapper)
