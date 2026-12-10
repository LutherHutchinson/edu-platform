"""Пункты бокового меню по ролям. Меню только показывает, права проверяет сервер на самой странице."""

from django.urls import reverse

from modules.identity import queries as identity
from modules.identity.exceptions import Unauthenticated


def context(request):
    try:
        actor = identity.get_actor(request.session)
    except Unauthenticated:
        return {}
    items = [("Главная", "identity:login"), ("Вступить в курс", "courses:join")]
    # без второго фактора страницы сотрудника отвечают отказом
    teacher = actor.mfa_passed and actor.has_role("teacher")
    if teacher:
        items.append(("Мои потоки", "courses:teaching"))
    if teacher or (actor.mfa_passed and actor.is_admin):
        items.append(("Сброс пароля студента", "workflows:issue"))
    items.append(("События", "identity:events"))
    links = [(label, reverse(name)) for label, name in items]
    return {"menu": [(label, url, request.path == url) for label, url in links]}
