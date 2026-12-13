from uuid import UUID, uuid4

from django.core.management.base import BaseCommand, CommandError

from modules.operations import commands, tasks
from shared.actor import ActorContext
from shared.errors import AppError


class Command(BaseCommand):
    help = "Показать остановленные события или отправить одно из них снова"

    def add_arguments(self, parser):
        parser.add_argument("event_id", nargs="?", type=UUID)

    def handle(self, *args, event_id, **options):
        if event_id is None:
            for stopped, kind, created_at in commands.stopped_events():
                self.stdout.write(f"{stopped} {kind} {created_at:%Y-%m-%d %H:%M} UTC")
            return
        try:
            tasks.redeliver(ActorContext(user_uuid=None, correlation_id=uuid4()), event_id)
        except AppError as err:
            raise CommandError(f"{err.code}: {err}") from err
        self.stdout.write("event queued")
