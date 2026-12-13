import getpass
from datetime import date
from uuid import UUID, uuid4

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from modules.academic_structure import commands as academic
from modules.courses import commands as courses
from modules.identity import commands as identity
from modules.identity import queries as users
from shared.actor import ActorContext
from shared.errors import AppError, Conflict


class Command(BaseCommand):
    help = "Настроить группы, курсы, потоки, преподавателей и авторов от имени admin; печатает UUID"

    def add_arguments(self, parser):
        actions = parser.add_subparsers(dest="action", required=True)

        def action(name, run):
            sub = actions.add_parser(name)
            sub.set_defaults(run=run)
            sub.add_argument("--admin-email", required=True)
            return sub

        group = action("group", _group)
        group.add_argument("--code", required=True)
        group.add_argument("--title", required=True)
        group.add_argument("--year", required=True, type=int)

        course = action("course", _course)
        course.add_argument("--code", required=True)
        course.add_argument("--title", required=True)

        release = action("release", _release)
        release.add_argument("--course", required=True, type=UUID)

        offering = action("offering", _offering)
        offering.add_argument("--release", required=True, type=UUID)
        offering.add_argument("--title", required=True)
        offering.add_argument("--starts", required=True, type=date.fromisoformat)
        offering.add_argument("--ends", required=True, type=date.fromisoformat)
        offering.add_argument("--group", required=True, type=UUID, action="append")

        teacher = action("teacher", _teacher)
        teacher.add_argument("--offering", required=True, type=UUID)
        teacher.add_argument("--email", required=True)
        teacher.add_argument("--group", type=UUID, help="без группы назначение на весь поток")

        content = action("content", _content)
        content.add_argument("--email", required=True)

    def handle(self, *args, run, admin_email, **options):
        try:
            created = run(_sign_in(admin_email), options)
        except AppError as err:
            raise CommandError(f"{err.code}: {err}") from err
        self.stdout.write(str(getattr(created, "uuid", created)))


def _sign_in(email):
    # пароль и код только из терминала: аргументы видны в списке процессов и истории команд
    password = getpass.getpass("password: ")
    code = getpass.getpass("TOTP code: ")
    session = identity.authenticate(ActorContext(user_uuid=None, correlation_id=uuid4()), email, password, code)
    return users.get_actor(session.to_session())


def _group(actor, opts):
    return academic.create_group(actor, opts["code"], opts["title"], opts["year"])


def _course(actor, opts):
    return courses.create_course(actor, opts["code"], opts["title"])


def _release(actor, opts):
    return courses.create_release(actor, opts["course"])


def _offering(actor, opts):
    return courses.create_offering(actor, opts["release"], opts["title"], opts["starts"], opts["ends"], opts["group"])


@transaction.atomic
def _teacher(actor, opts):
    user = users.find_user(actor, opts["email"])
    try:
        identity.assign_role(actor, user, "teacher", None)
    except Conflict:
        pass  # роль уже есть, добавляется только назначение на поток
    return courses.assign_teacher(actor, opts["offering"], user, opts["group"])


def _content(actor, opts):
    user = users.find_user(actor, opts["email"])
    try:
        identity.assign_role(actor, user, "content", None)
    except Conflict:
        pass  # роль уже есть
    return user
