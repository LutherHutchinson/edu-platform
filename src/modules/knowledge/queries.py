import re
from uuid import UUID

from django.db.models import F

from modules.knowledge.access import check_text, require_content
from modules.knowledge.contracts import ArticleCard, MaterialItem, MaterialSource, MaterialView
from modules.knowledge.exceptions import Forbidden, NotFound, ValidationError
from modules.knowledge.models import Lecture, LectureVersion, ReferenceArticle, ReferenceArticleVersion
from shared.headings import heading
from shared.markdown import excerpt, render

MARKS = re.compile(r"`|\*\*|__")


def get_lecture(actor, lecture):
    """Текущая версия лекции; зачисление проверяет workflow открытия, здесь его нет."""
    return _view(actor, Lecture, lecture, lecture_course=True)


def get_article(actor, article):
    return _view(actor, ReferenceArticle, article, lecture_course=False)


def lecture_titles(actor, course, uuids=None):
    """{uuid: название} опубликованных лекций курса (без uuids всех); доступ проверяет workflow."""
    if actor.user_uuid is None:
        raise Forbidden("sign in first")
    rows = LectureVersion.objects.filter(lecture__course_uuid=course, number=F("lecture__current_version"))
    if uuids is not None:
        rows = rows.filter(lecture__uuid__in=uuids)
    return _titles(rows.values_list("lecture__uuid", "markdown", "lecture__slug"))


def article_cards(actor):
    """Карточки опубликованных статей по алфавиту названий; зачисление проверяет workflow."""
    if actor.user_uuid is None:
        raise Forbidden("sign in first")
    rows = ReferenceArticleVersion.objects.filter(number=F("article__current_version")).values_list(
        "article__uuid", "markdown", "article__slug", "article__subject", "article__topic"
    )
    cards = (
        ArticleCard(uuid, heading(markdown, slug), subject, topic, *excerpt(markdown))
        for uuid, markdown, slug, subject, topic in rows
    )
    return sorted(cards, key=lambda card: card.title.casefold())


def search_articles(actor, query):
    """uuid опубликованных статей, где запрос есть в тексте или slug, без учёта регистра."""
    if actor.user_uuid is None:
        raise Forbidden("sign in first")
    # в Python, а не icontains: регистр кириллицы в базе зависит от её локали
    needle = _plain(query) or query.casefold()
    rows = ReferenceArticleVersion.objects.filter(number=F("article__current_version"))
    return {
        uuid
        for uuid, markdown, slug in rows.values_list("article__uuid", "markdown", "article__slug")
        if needle in _plain(markdown) or query.casefold() in slug
    }


def list_lectures(actor, course):
    require_content(actor)
    if not isinstance(course, UUID):
        raise ValidationError("курс должен быть UUID")
    rows = LectureVersion.objects.filter(lecture__course_uuid=course, number=F("lecture__current_version"))
    return _items(rows.values_list("lecture__uuid", "lecture__slug", "markdown", "number").order_by("lecture__slug"))


def list_articles(actor):
    require_content(actor)
    rows = ReferenceArticleVersion.objects.filter(number=F("article__current_version"))
    return _items(rows.values_list("article__uuid", "article__slug", "markdown", "number").order_by("article__slug"))


def lecture_source(actor, lecture):
    require_content(actor)
    row, version = _current(Lecture, lecture)
    return MaterialSource(row.uuid, row.course_uuid, row.slug, version.number, version.markdown, files=_files(version))


def article_source(actor, article):
    require_content(actor)
    row, version = _current(ReferenceArticle, article)
    return MaterialSource(row.uuid, None, row.slug, version.number, version.markdown, row.subject, row.topic)


def preview(actor, markdown):
    """(название, HTML) черновика тем же рендером, что у студента; ничего не сохраняет."""
    require_content(actor)
    check_text(markdown)
    return heading(markdown, "Без названия"), render(markdown)


def _files(version):
    return tuple(UUID(f) for f in version.attachments)


def _items(rows):
    return [MaterialItem(uuid, slug, heading(markdown, slug), number) for uuid, slug, markdown, number in rows]


def _plain(text):
    """Текст без разметки кода и выделения, в одну строку."""
    return " ".join(MARKS.sub("", text).split()).casefold()


def _titles(rows):
    return {uuid: heading(markdown, slug) for uuid, markdown, slug in rows}


def _view(actor, model, uuid, lecture_course):
    if actor.user_uuid is None:
        raise Forbidden("sign in first")
    row, version = _current(model, uuid)
    course = row.course_uuid if lecture_course else None
    title = heading(version.markdown, row.slug)
    files = _files(version) if lecture_course else ()
    return MaterialView(row.uuid, course, row.slug, version.number, title, render(version.markdown), files)


def _current(model, uuid):
    if not isinstance(uuid, UUID):
        raise ValidationError("идентификатор должен быть UUID")
    row = model.objects.filter(uuid=uuid).first()
    version = row and row.current_version and row.versions.filter(number=row.current_version).first()
    if not version:
        raise NotFound("not found")
    return row, version
