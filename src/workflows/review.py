"""Проверка работ преподавателем."""

from modules.assignments import queries as assignments
from modules.courses import queries as courses
from modules.identity import queries as identity


def list_page(actor, offering, page):
    found = assignments.review_queue(actor, offering, page=page)
    names = {u.uuid: u.full_name for u in identity.get_users(actor, [i.student for i in found.items])}
    course = courses.course_of(actor, offering)
    titles = assignments.assignment_titles(actor, course, [i.assignment for i in found.items])
    rows = [(i, names.get(i.student, ""), titles.get(i.assignment, "")) for i in found.items]
    return {"offering": offering, "rows": rows, "page": found.page, "has_next": found.has_next}
