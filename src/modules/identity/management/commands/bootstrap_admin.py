from uuid import uuid4

from django.core.management.base import BaseCommand, CommandError

from modules.identity import commands
from shared.actor import ActorContext
from shared.errors import AppError


class Command(BaseCommand):
    help = "Выдать первую роль admin зарегистрированному пользователю"

    def add_arguments(self, parser):
        parser.add_argument("email")

    def handle(self, *args, email, **options):
        try:
            commands.bootstrap_admin(ActorContext(user_uuid=None, correlation_id=uuid4()), email)
        except AppError as err:
            raise CommandError(f"{err.code}: {err}") from err
        self.stdout.write("admin assigned")
