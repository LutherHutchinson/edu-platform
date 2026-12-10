from dataclasses import replace
from urllib.parse import urlencode

from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from modules.identity import queries as accounts
from shared.errors import AppError
from workflows import password_reset, student
from workflows import practice as practices

START_REFUSALS = {
    "closed": "Доступ к заданию закрыт",
    "attempts_exhausted": "Попытки закончились",
}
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


def _student_page(request, template, build):
    try:
        context = build(accounts.get_actor(request.session))
    except AppError as err:
        if err.code == "unauthenticated":
            return redirect("identity:login")
        if err.code == "forbidden":
            raise PermissionDenied from err
        raise Http404 from err
    return render(request, template, context)


@require_GET
def courses(request):
    return _student_page(request, "workflows/courses.html", student.course_list)


@require_GET
def course(request, offering):
    tab = request.GET.get("tab")
    return _student_page(request, "workflows/course.html", lambda actor: student.course_page(actor, offering, tab))


@require_GET
def lecture(request, offering, lecture):
    return _student_page(
        request, "workflows/lecture.html", lambda actor: student.lecture_page(actor, offering, lecture)
    )


@require_GET
def reference(request):
    subject, topic, query = request.GET.get("subject"), request.GET.get("topic"), request.GET.get("q", "")
    return _student_page(
        request, "workflows/reference.html", lambda actor: student.reference(actor, subject, topic, query)
    )


@require_GET
def article(request, article):
    return _student_page(request, "workflows/article.html", lambda actor: student.article_page(actor, article))


@require_GET
def practice(request, offering, assignment):
    return _student_page(
        request, "workflows/practice.html", lambda actor: practices.practice_page(actor, offering, assignment)
    )


@require_POST
def start(request, offering, assignment):
    try:
        actor = accounts.get_actor(request.session)
        practices.start(actor, offering, assignment)
    except AppError as err:
        if err.code == "unauthenticated":
            return redirect("identity:login")
        if err.code in ("not_found", "forbidden"):
            raise Http404 from err
        page = practices.practice_page(actor, offering, assignment)
        page["error"] = START_REFUSALS.get(err.code, "Не удалось начать задание, попробуйте ещё раз")
        return render(request, "workflows/practice.html", page, status=409)
    return redirect("workflows:practice", offering, assignment)


@require_GET
def state(request, offering, assignment):
    try:
        database = practices.database_state(accounts.get_actor(request.session), offering, assignment)
    except AppError as err:
        if err.code == "unauthenticated":
            # обычный редирект htmx вставил бы страницу входа внутрь блока
            return HttpResponse(status=204, headers={"HX-Redirect": reverse("identity:login")})
        raise Http404 from err
    context = {"database": database, "offering": offering, "assignment": assignment}
    response = render(request, "workflows/practice_state.html", context)
    if database != "preparing":
        response["HX-Refresh"] = "true"
    return response
