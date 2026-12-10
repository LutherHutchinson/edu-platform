from uuid import UUID

from modules.knowledge.contracts import MaterialView
from modules.knowledge.exceptions import Forbidden, NotFound, ValidationError
from modules.knowledge.models import Lecture, ReferenceArticle
from modules.knowledge.render import render
from shared.headings import heading


def get_lecture(actor, lecture):
    """Текущая версия лекции; зачисление проверяет workflow открытия, здесь его нет."""
    return _view(actor, Lecture, lecture, lecture_course=True)


def get_article(actor, article):
    return _view(actor, ReferenceArticle, article, lecture_course=False)


def lecture_titles(actor, course, uuids):
    """{uuid: название} опубликованных лекций курса, без текста; доступ по расписанию проверяет workflow."""
    if actor.user_uuid is None:
        raise Forbidden("sign in first")
    titles = {}
    for row in Lecture.objects.filter(uuid__in=uuids, course_uuid=course, current_version__isnull=False):
        version = row.versions.get(number=row.current_version)
        titles[row.uuid] = heading(version.markdown, row.slug)
    return titles


def article_titles(actor):
    """{uuid: название} всех опубликованных статей; зачисление проверяет workflow."""
    if actor.user_uuid is None:
        raise Forbidden("sign in first")
    titles = {}
    for row in ReferenceArticle.objects.filter(current_version__isnull=False):
        version = row.versions.get(number=row.current_version)
        titles[row.uuid] = heading(version.markdown, row.slug)
    return titles


def _view(actor, model, uuid, lecture_course):
    if actor.user_uuid is None:
        raise Forbidden("sign in first")
    if not isinstance(uuid, UUID):
        raise ValidationError("идентификатор должен быть UUID")
    row = model.objects.filter(uuid=uuid).first()
    version = row and row.current_version and row.versions.filter(number=row.current_version).first()
    if not version:
        raise NotFound("not found")
    course = row.course_uuid if lecture_course else None
    return MaterialView(row.uuid, course, row.slug, version.number, render(version.markdown))
