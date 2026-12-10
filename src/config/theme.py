"""Тема интерфейса хранится в cookie: работает без JS и без мигания при загрузке."""

from django.http import HttpResponseRedirect
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

THEMES = {"light": "Светлая", "mid": "Промежуточная", "dark": "Тёмная"}
DEFAULT = "light"
COOKIE = "theme"
YEAR = 365 * 24 * 3600


def context(request):
    chosen = request.COOKIES.get(COOKIE)
    return {"theme": chosen if chosen in THEMES else DEFAULT, "themes": THEMES.items()}


@require_POST
def switch(request):
    target = request.POST.get("next", "")
    if not url_has_allowed_host_and_scheme(target, {request.get_host()}, require_https=request.is_secure()):
        target = "/login"
    res = HttpResponseRedirect(target)
    chosen = request.POST.get(COOKIE)
    if chosen in THEMES:
        res.set_cookie(COOKIE, chosen, max_age=YEAR, secure=True, httponly=True, samesite="Lax")
    return res
