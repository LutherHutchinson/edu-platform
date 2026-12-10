"""Страницы студента: расписание из courses, названия из knowledge и assignments."""

from django.utils import timezone

from modules.assignments import queries as assignments
from modules.courses import queries as courses
from modules.knowledge import queries as knowledge


def course_list(actor):
    return {"offerings": courses.my_offerings(actor)}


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


def _items(actor, schedule, kind, titles_of, now):
    rows = [t for t in schedule.targets if t.target.type == kind]
    titles = titles_of(actor, schedule.offering.course_uuid, [t.target.uuid for t in rows])
    # правило на неопубликованный или чужой для курса материал не показываем
    return [
        {"uuid": t.target.uuid, "title": titles[t.target.uuid], "opens_at": t.opens_at, "is_open": t.opens_at <= now}
        for t in rows
        if t.target.uuid in titles
    ]
