"""Курсы и сроки для главной студента; identity их не знает, поэтому склейка снаружи."""

import re

from django.utils.functional import SimpleLazyObject

from modules.identity import queries as identity
from modules.identity.exceptions import Unauthenticated
from workflows import student


def context(request):
    # считается только там, где шаблон спрашивает, то есть на главной
    return {"home": SimpleLazyObject(lambda: _home(request))}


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
