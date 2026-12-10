"""Страницы студента: расписание из courses, названия из knowledge и assignments."""

import re

from django.utils import timezone

from modules.assignments import queries as assignments
from modules.courses import queries as courses
from modules.knowledge import queries as knowledge
from workflows import materials

DEADLINES = 5
FIRST_HEADING = re.compile(r"\A<h[1-6]>.*?</h[1-6]>\n?", re.S)


def course_list(actor):
    return {"offerings": courses.my_offerings(actor)}


def home(actor):
    """Курсы студента и пять ближайших сроков по всем потокам."""
    now = timezone.now()
    offerings = courses.my_offerings(actor)
    deadlines = [
        item | {"offering": offering}
        for offering in offerings
        for item in course_page(actor, offering.uuid)["practices"]
        if item["due_at"] and item["due_at"] > now
    ]
    deadlines.sort(key=lambda item: item["due_at"])
    return {"offerings": offerings, "deadlines": deadlines[:DEADLINES]}


def course_page(actor, offering):
    """Открытые и ещё не открытые лекции и практики потока."""
    now = timezone.now()
    schedule = courses.offering_schedule(actor, offering, now)
    lectures = _items(actor, schedule, "lecture", knowledge.lecture_titles, now)
    practices = _items(actor, schedule, "assignment", assignments.assignment_titles, now)
    for item in practices:
        deadline = courses.effective_deadline(actor, actor.user_uuid, offering, item["uuid"])
        item["due_at"] = deadline and deadline.due_at
    return {"offering": schedule.offering, "lectures": lectures, "practices": practices}


def lecture_page(actor, offering, lecture):
    """Открытая лекция и соседние по порядку открытия."""
    view = materials.open_lecture(actor, offering, lecture)
    lectures = course_page(actor, offering)["lectures"]
    here = next(i for i, item in enumerate(lectures) if item["uuid"] == lecture)
    return {
        "offering": offering,
        "title": lectures[here]["title"],
        # заголовок уже стоит в шапке страницы
        "html": FIRST_HEADING.sub("", view.html),
        "previous": lectures[here - 1] if here else None,
        "next": lectures[here + 1] if here + 1 < len(lectures) else None,
    }


def reference(actor):
    materials.require_enrollment(actor)
    titles = knowledge.article_titles(actor)
    return {"articles": sorted(titles.items(), key=lambda item: item[1].casefold())}


def article_page(actor, article):
    view = materials.open_article(actor, article)
    title = knowledge.article_titles(actor)[article]
    return {"title": title, "html": FIRST_HEADING.sub("", view.html)}


def _items(actor, schedule, kind, titles_of, now):
    rows = [t for t in schedule.targets if t.target.type == kind]
    titles = titles_of(actor, schedule.offering.course_uuid, [t.target.uuid for t in rows])
    # правило на неопубликованный или чужой для курса материал не показываем
    return [
        {"uuid": t.target.uuid, "title": titles[t.target.uuid], "opens_at": t.opens_at, "is_open": t.opens_at <= now}
        for t in rows
        if t.target.uuid in titles
    ]
