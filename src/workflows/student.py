"""Страницы студента: расписание из courses, названия из knowledge и assignments."""

import re
from datetime import timedelta

from django.utils import timezone

from modules.assignments import queries as assignments
from modules.courses import queries as courses
from modules.courses.exceptions import NotFound
from modules.knowledge import queries as knowledge
from modules.storage import queries as storage
from workflows import materials

DEADLINES = 5
WEEKS = 52
WEEKDAYS = ("Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс")
TABS = ("lectures", "practices")
RELATED = 5
NO_SUBJECT = "Прочее"
NO_TOPIC = "Без темы"
QUERY_LIMIT = 100
FIRST_HEADING = re.compile(r"\A<h[1-6]>.*?</h[1-6]>\n?", re.S)


def course_list(actor):
    """Курсы студента с ближайшим сроком каждого."""
    now = timezone.now()
    return {"cards": [_course_card(actor, offering, now) for offering in courses.my_offerings(actor)]}


def _course_card(actor, offering, now):
    practices = _practices(actor, courses.offering_schedule(actor, offering.uuid), now)
    ahead = [item["due_at"] for item in practices if item["due_at"] and item["due_at"] > now]
    return {"offering": offering, "next_due": min(ahead, default=None)}


def home(actor, week=0):
    """Курсы, пять ближайших сроков и неделя со сроками и открытиями; week это сдвиг от текущей."""
    now = timezone.now()
    week = max(-WEEKS, min(WEEKS, week))
    rows, events, deadlines = [], [], []
    for offering in courses.my_offerings(actor):
        schedule = courses.offering_schedule(actor, offering.uuid)
        # календарю нужно и прошедшее, спискам только актуальное
        dated = _with_deadlines(actor, schedule, now)
        practices = [item for item in dated if _is_current(item, now)]
        ahead = sorted((p for p in practices if p["due_at"] and p["due_at"] > now), key=lambda p: p["due_at"])
        rows.append({"offering": offering, "next": ahead[0] if ahead else None})
        deadlines += [item | {"offering": offering} for item in ahead]
        events += [_due_event(item, offering, now) for item in dated if item["due_at"]]
        lectures = _items(actor, schedule, "lecture", knowledge.lecture_titles, now)
        events += [_opening_event(item, offering, now) for item in lectures]
    deadlines.sort(key=lambda item: item["due_at"])
    return {
        "rows": rows,
        "deadlines": [_counted(item, now) for item in deadlines[:DEADLINES]],
        "week": _week(events, timezone.localtime(now).date(), week),
    }


def _due_event(item, offering, now):
    return {
        "at": item["due_at"],
        "kind": "срок",
        "title": item["title"],
        "offering": offering,
        "todo": item["due_at"] > now and not item["is_closed"],
        "closed": item["is_closed"],
        "access_until": item["access_until"],
    }


def _opening_event(item, offering, now):
    return {
        "at": item["opens_at"],
        "kind": "откроется" if item["opens_at"] > now else "открылась",
        "title": item["title"],
        "offering": offering,
        "closed": item["closes_at"] <= now,
    }


def _week(events, today, shift):
    """Семь дней с понедельника; у каждого его события по времени."""
    monday = today - timedelta(days=today.weekday()) + timedelta(weeks=shift)
    days = []
    for offset, name in enumerate(WEEKDAYS):
        date = monday + timedelta(days=offset)
        items = sorted((e for e in events if timezone.localtime(e["at"]).date() == date), key=lambda e: e["at"])
        days.append({"date": date, "name": name, "is_today": date == today, "is_past": date < today, "items": items})
    return {
        "days": days,
        "first": monday,
        "last": monday + timedelta(days=6),
        "previous": shift - 1,
        "next": shift + 1,
    }


def course_page(actor, offering, tab=None):
    """Лекции и практики потока; tab сужает список, незнакомый не фильтрует."""
    now = timezone.now()
    schedule = courses.offering_schedule(actor, offering)
    practices = _course_practices(actor, schedule, now)
    ahead = [i for i in practices if i["due_at"] and i["due_at"] > now and not i["is_closed"]]
    next_up = min(ahead, key=lambda item: item["due_at"], default=None)
    return {
        "tab": tab if tab in TABS else None,
        "offering": schedule.offering,
        "lectures": _lectures(actor, schedule, now),
        "practices": practices,
        "next_up": next_up and _counted(next_up, now),
    }


def lecture_page(actor, offering, lecture):
    """Открытая лекция и соседние по порядку открытия."""
    view = materials.open_lecture(actor, offering, lecture)
    now = timezone.now()
    schedule = courses.offering_schedule(actor, offering)
    lectures = _lectures(actor, schedule, now)
    # окно могло закрыться или смениться группа между двумя чтениями
    here = next((i for i, item in enumerate(lectures) if item["uuid"] == lecture), None)
    if here is None:
        raise NotFound("not found")
    return {
        "offering": offering,
        "lecture": lecture,
        "files": storage.get_versions(actor, view.files),
        "number": lectures[here]["number"],
        "practices": _practices(actor, schedule, now),
        "title": view.title,
        # заголовок уже стоит в шапке страницы
        "html": FIRST_HEADING.sub("", view.html),
        "previous": lectures[here - 1] if here else None,
        "next": lectures[here + 1] if here + 1 < len(lectures) else None,
    }


def reference(actor, subject=None, topic=None, query=""):
    """Статьи выбранного предмета по темам либо найденное по всем предметам."""
    materials.require_enrollment(actor)
    cards = knowledge.article_cards(actor)
    query = " ".join(query.split())[:QUERY_LIMIT]
    if query:
        groups = _found(cards, knowledge.search_articles(actor, query))
        return {"query": query, "groups": groups, "found": sum(len(entries) for _, entries in groups)}
    subjects = _by_name(cards, "subject")
    if not subjects:
        return {"groups": []}
    subject = subject if subject in subjects else next(iter(subjects))
    topics = _by_name(subjects[subject], "topic")
    topic = topic if topic in topics else None
    return {
        "subject": subject,
        "subjects": [(name, name or NO_SUBJECT, name == subject) for name in subjects],
        "topics": [(None, "Все темы", len(subjects[subject]), topic is None)]
        + [(name, name or NO_TOPIC, len(found), name == topic) for name, found in topics.items()],
        "groups": [(name or NO_TOPIC, _with_related(found)) for name, found in topics.items() if topic in (None, name)],
    }


def _found(cards, uuids):
    """Найденные карточки по предмету и теме; соседей берём из всех, а не только найденных."""
    groups = []
    for subject, in_subject in _by_name(cards, "subject").items():
        for topic, in_topic in _by_name(in_subject, "topic").items():
            entries = [(card, related) for card, related in _with_related(in_topic) if card.uuid in uuids]
            if entries:
                groups.append((f"{subject or NO_SUBJECT} · {topic or NO_TOPIC}", entries))
    return groups


def _by_name(cards, field):
    """Карточки по предмету или теме по алфавиту, безымянные в конце."""
    found = {}
    for card in cards:
        found.setdefault(getattr(card, field), []).append(card)
    return {name: found[name] for name in sorted(found, key=lambda name: (not name, name.casefold()))}


def _with_related(cards):
    return [(card, [other for other in cards if other.uuid != card.uuid][:RELATED]) for card in cards]


def article_page(actor, article):
    """Статья с её местом в справочнике и соседями по теме."""
    view = materials.open_article(actor, article)
    cards = knowledge.article_cards(actor)
    here = next(card for card in cards if card.uuid == article)
    return {
        "title": view.title,
        "html": FIRST_HEADING.sub("", view.html),
        "subject": here.subject,
        "subject_label": here.subject or NO_SUBJECT,
        "topic": here.topic,
        "topic_label": here.topic or NO_TOPIC,
        "related": [c for c in cards if (c.subject, c.topic) == (here.subject, here.topic) and c.uuid != article],
    }


def _counted(item, now):
    """Сколько полных дней осталось до срока, со склонением."""
    days = (item["due_at"] - now).days
    tail = days % 100 if 11 <= days % 100 <= 14 else days % 10
    word = "день" if tail == 1 else "дня" if 2 <= tail <= 4 else "дней"
    if not days:
        return item | {"days_left": "<1", "days_word": "дня"}
    return item | {"days_left": days, "days_word": word}


def _lectures(actor, schedule, now):
    """Незакрытые лекции; номер считается по всему курсу, чтобы не сдвигался после закрытия ранних."""
    items = _items(actor, schedule, "lecture", knowledge.lecture_titles, now)
    return [item | {"number": n} for n, item in enumerate(items, 1) if item["closes_at"] > now]


def _practices(actor, schedule, now):
    return [item for item in _with_deadlines(actor, schedule, now) if _is_current(item, now)]


def _course_practices(actor, schedule, now):
    """К текущим добавляет закрытые с начатой попыткой: их можно читать."""
    items = _with_deadlines(actor, schedule, now)
    for item in items:
        item["has_attempt"] = item["is_closed"] and bool(
            assignments.get_attempt(actor, schedule.offering.uuid, item["uuid"])
        )
    return [item for item in items if item["has_attempt"] or _is_current(item, now)]


def _is_current(item, now):
    """Закрытая практика остаётся в списке, пока по ней не прошёл срок, например личное продление."""
    return not item["is_closed"] or bool(item["due_at"] and item["due_at"] > now)


def _with_deadlines(actor, schedule, now):
    items = _items(actor, schedule, "assignment", assignments.assignment_titles, now)
    uuids = [item["uuid"] for item in items]
    deadlines = courses.effective_deadlines(actor, actor.user_uuid, schedule.offering.uuid, uuids)
    for item in items:
        due = deadlines.get(item["uuid"])
        item["due_at"] = due and due.due_at
        item["is_closed"] = item["closes_at"] <= now
        # доступ закрывается раньше срока, студенту важна эта дата
        short = due and not item["is_closed"] and item["closes_at"] < due.due_at
        item["access_until"] = item["closes_at"] if short else None
    return items


def _items(actor, schedule, kind, titles_of, now):
    rows = [t for t in schedule.targets if t.target.type == kind]
    titles = titles_of(actor, schedule.offering.course_uuid, [t.target.uuid for t in rows])
    # правило на неопубликованный или чужой для курса материал не показываем
    return [
        {
            "uuid": t.target.uuid,
            "title": titles[t.target.uuid],
            "opens_at": t.opens_at,
            "closes_at": t.closes_at,
            "is_open": t.opens_at <= now < t.closes_at,
        }
        for t in rows
        if t.target.uuid in titles
    ]
