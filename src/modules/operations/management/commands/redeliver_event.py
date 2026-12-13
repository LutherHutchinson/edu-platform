from uuid import UUID, uuid4

from django.core.management.base import BaseCommand, CommandError
from redis import RedisError

from modules.operations import commands, tasks
from shared.actor import ActorContext
from shared.errors import AppError


class Command(BaseCommand):
    help = "Показать остановленные события или отправить их снова"

    def add_arguments(self, parser):
        target = parser.add_mutually_exclusive_group()
        target.add_argument("event_id", nargs="?", type=UUID)
        target.add_argument("--all", action="store_true", dest="every", help="все остановленные события")

    def handle(self, *args, event_id, every, **options):
        actor = ActorContext(user_uuid=None, correlation_id=uuid4())
        if event_id:
            self._redeliver(actor, event_id)
            self.stdout.write("event queued")
            return
        stopped = commands.stopped_events(actor)
        if every:
            for row in stopped:
                self._redeliver(actor, row[0])
            self.stdout.write(f"events queued: {len(stopped)}")
            return
        for uuid, kind, created_at in stopped:
            self.stdout.write(f"{uuid} {kind} {created_at:%Y-%m-%d %H:%M} UTC")

    def _redeliver(self, actor, event_id):
        try:
            tasks.redeliver(actor, event_id)
        except AppError as err:
            raise CommandError(f"{err.code}: {err}") from err
        except RedisError as err:
            raise CommandError("unavailable: redis is not available") from err
