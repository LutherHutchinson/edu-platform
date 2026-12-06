from django.utils import timezone

from modules.courses import queries as courses
from modules.courses.contracts import Target
from modules.courses.exceptions import NotFound
from modules.knowledge import queries as knowledge


def open_lecture(actor, offering, lecture):
    """Лекция по доступности цели; чужая для курса потока лекция неотличима от закрытой."""
    _check(actor, offering, "lecture", lecture)
    view = knowledge.get_lecture(actor, lecture)
    if view.course_uuid != courses.course_of(actor, offering):
        raise NotFound("not found")
    return view


def open_article(actor, offering, article):
    _check(actor, offering, "article", article)
    return knowledge.get_article(actor, article)


def _check(actor, offering, kind, uuid):
    courses.check_access(actor, actor.user_uuid, offering, Target(kind, uuid), timezone.now())
