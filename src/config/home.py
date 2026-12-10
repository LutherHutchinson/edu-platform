"""Данные других модулей для страниц identity: курсы и сроки на главной, группа в настройках."""

import re

from django.utils.functional import SimpleLazyObject

from modules.academic_structure import queries as academic
from modules.identity import queries as identity
from modules.identity.exceptions import Unauthenticated
from workflows import student


def context(request):
    # считается только там, где шаблон спрашивает, то есть на главной
    return {
        "home": SimpleLazyObject(lambda: _home(request)),
        "my_group": SimpleLazyObject(lambda: _group(request)),
    }


def _group(request):
    try:
        actor = identity.get_actor(request.session)
    except Unauthenticated:
        return None
    return None if actor.roles else academic.current_group(actor, actor.user_uuid)


def _home(request):
    try:
        actor = identity.get_actor(request.session)
    except Unauthenticated:
        return None
    if actor.roles:
        return None
    week = request.GET.get("week", "")
    # длинную строку цифр int() не разбирает, а дальше года всё равно не листаем
    return student.home(actor, int(week) if re.fullmatch(r"-?\d{1,3}", week) else 0)
