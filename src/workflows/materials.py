from django.utils import timezone

from modules.audit import commands as audit
from modules.audit.contracts import FILE, ObjectRef
from modules.courses import queries as courses
from modules.courses.contracts import Target
from modules.courses.exceptions import NotFound
from modules.knowledge import queries as knowledge
from modules.storage import queries as storage
from modules.storage.exceptions import ChecksumMismatch


def open_lecture(actor, offering, lecture):
    """Лекция по доступности цели; чужая для курса потока лекция неотличима от закрытой."""
    _check(actor, offering, "lecture", lecture)
    view = knowledge.get_lecture(actor, lecture)
    if view.course_uuid != courses.course_of(actor, offering):
        raise NotFound("not found")
    return view


def lecture_files(actor, offering, lecture):
    return storage.get_versions(actor, open_lecture(actor, offering, lecture).files)


def attachment_token(actor, offering, lecture, file):
    """Токен скачивания после тех же проверок, что и открытие лекции."""
    if file not in open_lecture(actor, offering, lecture).files:
        raise NotFound("not found")
    return storage.download_link(actor, file)


def download(actor, token):
    try:
        return storage.open_download(actor, token)
    except ChecksumMismatch as err:
        audit.record(actor, "file.checksum_mismatch", ObjectRef(FILE, err.version), "скачивание", {})
        raise


def open_article(actor, article):
    """Статьи справочника видны всем зачисленным без расписания."""
    require_enrollment(actor)
    return knowledge.get_article(actor, article)


def require_enrollment(actor):
    if not courses.my_offerings(actor):
        raise NotFound("not found")


def _check(actor, offering, kind, uuid):
    courses.check_access(actor, actor.user_uuid, offering, Target(kind, uuid), timezone.now())
