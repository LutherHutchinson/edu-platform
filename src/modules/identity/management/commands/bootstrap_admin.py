from uuid import uuid4

from django.core.management.base import BaseCommand, CommandError

from modules.identity import commands
from modules.identity.models import User
from shared.actor import ActorContext
from shared.errors import AppError


class Command(BaseCommand):
    help = "Выдать первую роль admin зарегистрированному пользователю"

    def add_arguments(self, parser):
        parser.add_argument("email")
        parser.add_argument("--yes", action="store_true", help="не спрашивать подтверждение")

    def handle(self, *args, email, yes, **options):
        if not yes:
            self._confirm(email)
        try:
            commands.bootstrap_admin(ActorContext(user_uuid=None, correlation_id=uuid4()), email)
        except AppError as err:
            raise CommandError(f"{err.code}: {err}") from err
        self.stdout.write("admin assigned")

    def _confirm(self, email):
        # email не подтверждается: чужую регистрацию на этот адрес может заметить только оператор
        user = User.objects.filter(email=email.strip().lower()).first()
        if user is None:
            raise CommandError("not_found: user not found")
        # repr: данные из регистрации не должны управлять терминалом
        self.stdout.write(f"{user.email!r}: {user.full_name!r}, registered {user.created_at:%Y-%m-%d %H:%M} UTC")
        try:
            answer = input("assign admin? [y/N] ")
        except EOFError:
            answer = ""
        if answer.strip().lower() not in ("y", "yes", "д", "да"):
            raise CommandError("aborted")
