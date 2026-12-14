"""Публикация лекций и статей из браузера (WORK-M1A-027); права проверяют команды и запросы модулей."""

import hashlib

from modules.courses import queries as courses
from modules.knowledge import commands, queries
from modules.knowledge.exceptions import Conflict, ValidationError, VersionConflict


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
        return _form(courses.get_course(actor, course), None, {"slug": "", "markdown": "", "expected_number": "0"})
    source = queries.lecture_source(actor, lecture)
    form = {"markdown": source.markdown, "expected_number": str(source.number)}
    return _form(courses.get_course(actor, source.course_uuid), source, form)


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
    try:
        return commands.load_lecture(actor, course, slug, text, [], _checksum(text), expected).uuid
    except VersionConflict:
        for item in queries.list_lectures(actor, course):
            if item.slug == slug:
                if queries.lecture_source(actor, item.uuid).markdown == text:
                    return item.uuid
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


def _refuse_taken(page):
    # форма нового материала: версия ни при чём, занят адрес
    if not page["source"]:
        raise Conflict("Адрес уже занят другим материалом, выберите другой.")


def _form(course, source, form):
    return {"course": course, "source": source, "form": form, "is_article": course is None}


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
