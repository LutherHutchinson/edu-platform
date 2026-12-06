from dataclasses import replace
from urllib.parse import urlencode

from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from modules.identity import queries as accounts
from shared.errors import AppError
from workflows import password_reset

ERRORS = {
    "unauthenticated": (401, "Войдите, чтобы продолжить"),
    "forbidden": (403, "Действие запрещено"),
    "not_found": (404, "Учётная запись недоступна"),
}


# ссылка показывается один раз и не должна остаться в кеше
@never_cache
@require_http_methods(["GET", "POST"])
def issue(request):
    try:
        actor = replace(accounts.get_actor(request.session), client_addr=request.META.get("REMOTE_ADDR"))
        if request.method == "GET":
            return render(request, "workflows/issue.html")
        reset = password_reset.issue_for_student(actor, request.POST.get("email", ""))
    except AppError as err:
        status, text = ERRORS[err.code]
        return render(request, "workflows/issue.html", {"error": text}, status=status)
    link = request.build_absolute_uri(reverse("identity:reset") + "?" + urlencode({"token": reset.token}))
    return render(request, "workflows/issue.html", {"link": link, "expires_at": reset.expires_at})
