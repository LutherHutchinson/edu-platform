"""Публикация лекций и статей из браузера (WORK-M1A-027); права проверяют команды и запросы модулей."""

import hashlib
from contextlib import contextmanager

from django.conf import settings
from django.db import connection

from modules.courses import queries as courses
from modules.knowledge import commands, queries
from modules.knowledge.exceptions import Conflict, ValidationError, VersionConflict
from modules.storage import commands as storage_commands
from modules.storage import queries as storage


def home_page(actor):
    # list_courses пускает и admin, а страницы материалов только для автора
    articles = queries.list_articles(actor)
    return {"courses": courses.list_courses(actor), "articles": len(articles)}


def course_page(actor, course):
    items = queries.list_lectures(actor, course)
    return {"course": courses.get_course(actor, course), "items": items}


def articles_page(actor):
    return {"items": queries.list_articles(actor)}


def lecture_form(actor, course=None, lecture=None):
    if lecture is None:
        queries.list_lectures(actor, course)
        form = {"slug": "", "markdown": "", "expected_number": "0"}
        return _form(courses.get_course(actor, course), None, form)
    source = queries.lecture_source(actor, lecture)
    form = {"markdown": source.markdown, "expected_number": str(source.number)}
    page = _form(courses.get_course(actor, source.course_uuid), source, form)
    page["files"] = storage.get_versions(actor, source.files)
    page["keep"] = [str(uuid) for uuid in source.files]
    return page


def article_form(actor, article=None):
    if article is None:
        queries.list_articles(actor)
        form = {"slug": "", "markdown": "", "expected_number": "0", "subject": "", "topic": ""}
        return _form(None, None, form)
    source = queries.article_source(actor, article)
    form = {"markdown": source.markdown, "expected_number": str(source.number)}
    return _form(None, source, form | {"subject": source.subject, "topic": source.topic})


def preview(actor, markdown):
    title, html = queries.preview(actor, markdown)
    return {"title": title, "html": html}


def publish_lecture(actor, page):
    form, course = page["form"], page["course"].uuid
    slug, text = _slug(page), form["markdown"]
    expected = _expected(form["expected_number"])
    keep, uploads = page["keep"], page["uploads"]
    if len(keep) + len(uploads) > commands.FILES_LIMIT:
        raise ValidationError(f"не больше {commands.FILES_LIMIT} файлов на лекцию")
    with _one_publisher(course, slug):
        try:
            # до загрузки файлов: повтор и устаревшая форма не должны оставлять копии на диске
            current = _published(actor, course, slug)
            if (current.number if current else 0) != expected:
                raise VersionConflict("material was changed")
            _check_kept(actor, current, keep)
            files = keep + [_store(actor, upload) for upload in uploads]
            return commands.load_lecture(actor, course, slug, text, files, _checksum(text), expected).uuid
        except VersionConflict:
            current = _published(actor, course, slug)
            if current:
                if _same(actor, current.uuid, text, keep, uploads):
                    return current.uuid
                _refuse_taken(page)
            raise


def publish_article(actor, page):
    form = page["form"]
    slug, text = _slug(page), form["markdown"]
    subject, topic = form["subject"], form["topic"]
    expected = _expected(form["expected_number"])
    try:
        return commands.load_article(actor, slug, text, _checksum(text), subject, topic, expected).uuid
    except VersionConflict:
        for item in queries.list_articles(actor):
            if item.slug == slug:
                found = queries.article_source(actor, item.uuid)
                if (found.markdown, found.subject, found.topic) == (text, subject, topic):
                    return item.uuid
                _refuse_taken(page)
        raise


@contextmanager
def _one_publisher(course, slug):
    """Второй запрос той же формы ждёт первый и не загружает файлы повторно."""
    # замок на сессию: внешняя транзакция откатила бы аудит повреждённого файла
    key = f"lecture:{course}:{_checksum(slug)}"
    with connection.cursor() as cur:
        cur.execute("SELECT pg_advisory_lock(hashtextextended(%s, 0))", [key])
    try:
        yield
    finally:
        with connection.cursor() as cur:
            cur.execute("SELECT pg_advisory_unlock(hashtextextended(%s, 0))", [key])


def _published(actor, course, slug):
    return next((item for item in queries.list_lectures(actor, course) if item.slug == slug), None)


def _check_kept(actor, current, keep):
    """Отметки «оставить» бывают только у файлов действующей версии."""
    attached = {str(uuid) for uuid in queries.lecture_source(actor, current.uuid).files} if current else set()
    if not set(keep) <= attached:
        raise ValidationError("форма устарела, откройте страницу заново")


def _store(actor, upload):
    # имя и размер проверяются до чтения файла в память
    session = storage_commands.start_upload(actor, upload.name, upload.size)
    return str(storage_commands.complete_upload(actor, session.uuid, upload.read()).uuid)


def _same(actor, lecture, text, keep, uploads):
    """Опубликовано ровно то, что прислала форма."""
    source = queries.lecture_source(actor, lecture)
    if source.markdown != text or not set(keep) <= {str(uuid) for uuid in source.files}:
        return False
    sent = [(file.name, file.sha256) for file in storage.get_versions(actor, keep)]
    for upload in uploads:
        upload.seek(0)
        sent.append((upload.name, hashlib.sha256(upload.read()).hexdigest()))
    return sent == [(file.name, file.sha256) for file in storage.get_versions(actor, source.files)]


def _refuse_taken(page):
    # форма нового материала: версия ни при чём, занят адрес
    if not page["source"]:
        raise Conflict("Адрес уже занят другим материалом, выберите другой.")


def _form(course, source, form):
    return {
        "course": course,
        "source": source,
        "form": form,
        "is_article": course is None,
        "files_limit": commands.FILES_LIMIT,
        "files_max": settings.FILES_MAX,
    }


def _slug(page):
    # у опубликованного материала адрес не меняется, значение из формы не берётся
    return page["source"].slug if page["source"] else page["form"]["slug"]


def _expected(text):
    if not (text.isdecimal() and len(text) < 10):
        raise ValidationError("форма устарела, откройте страницу заново")
    return int(text)


def _checksum(text):
    # непарные суррогаты отклонит команда, здесь они не должны ронять страницу
    return hashlib.sha256(text.encode(errors="replace")).hexdigest()
