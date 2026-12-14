"""Пункты бокового меню по ролям. Меню только показывает, права проверяет сервер на самой странице."""

from django.urls import reverse
from django.utils.functional import SimpleLazyObject

from modules.identity import queries as identity
from modules.identity.exceptions import Unauthenticated

HOME = "M3 11l9-8 9 8v10a1 1 0 0 1-1 1h-5v-7H9v7H4a1 1 0 0 1-1-1z"
COURSES = "M4 4h12a3 3 0 0 1 3 3v13H7a3 3 0 0 1-3-3zM4 17a3 3 0 0 1 3-3h12"
REFERENCE = "M6 3h12v18l-6-4-6 4z"
JOIN = "M4 4h12a3 3 0 0 1 3 3v13H7a3 3 0 0 1-3-3zM4 17a3 3 0 0 1 3-3h12M11.5 6.5v5M9 9h5"
TEACHING = "M3 6a2 2 0 0 1 2-2h5l2 3h7a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"
MATERIALS = "M4 20h4l11-11-4-4L4 16zM13.5 6.5l4 4"
KEY = "M7 14a4 4 0 1 1 3.5-2l9 9M16 18l2 2M13 15l2 2"


def context(request):
    # страницам ошибок меню не нужно: пока шаблон его не просит, сессия и база не читаются
    return {
        "menu": SimpleLazyObject(lambda: _links(request)),
        "account": SimpleLazyObject(lambda: _account(request)),
    }


def _account(request):
    try:
        actor = identity.get_actor(request.session)
    except Unauthenticated:
        return None
    return {"name": identity.own_name(actor), "email": identity.own_email(actor), "role": _role_label(actor)}


def _role_label(actor):
    if actor.has_role("teacher"):
        return "Преподаватель"
    if actor.is_admin:
        return "Администратор"
    return "Редактор" if actor.has_role("content") else "Студент"


def _links(request):
    try:
        actor = identity.get_actor(request.session)
    except Unauthenticated:
        return []
    items = [("Главная", "identity:login", HOME)]
    # вступают в курс только учётные записи без ролей
    if not actor.roles:
        items.append(("Мои курсы", "workflows:courses", COURSES))
        items.append(("Справочник", "workflows:reference", REFERENCE))
        items.append(("Вступить в курс", "courses:join", JOIN))
    # без второго фактора страницы сотрудника отвечают отказом
    teacher = actor.mfa_passed and actor.has_role("teacher")
    if teacher:
        items.append(("Мои потоки", "courses:teaching", TEACHING))
    if actor.mfa_passed and actor.has_role("content"):
        items.append(("Материалы", "workflows:materials", MATERIALS))
    if teacher or (actor.mfa_passed and actor.is_admin):
        items.append(("Сброс пароля", "workflows:issue", KEY))
    links = [(label, reverse(name), icon) for label, name, icon in items]
    return [(label, url, request.path == url, icon) for label, url, icon in links]
