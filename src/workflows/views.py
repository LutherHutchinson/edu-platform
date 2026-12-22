from dataclasses import replace
from urllib.parse import urlencode
from uuid import UUID, uuid4

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.http import content_disposition_header
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from modules.environments.contracts import POSTGRESQL
from modules.identity import queries as accounts
from shared.errors import AppError
from workflows import assigning, authoring, packaging, password_reset, review, sandbox, schedule, student, templating
from workflows import materials as access
from workflows import practice as practices

START_REFUSALS = {
    "closed": "Доступ к заданию закрыт",
    "attempts_exhausted": "Попытки закончились",
}
RESET_REFUSALS = {
    "closed": START_REFUSALS["closed"],
    "conflict": "Эта попытка уже отправлена или база пока занята. Обновите страницу и попробуйте ещё раз.",
    "version_conflict": "База задания уже обновилась. Обновите страницу.",
    "submission_pending": "Пока работа с этой базой отправляется, сбросить её нельзя.",
}
RUN_REFUSALS = {
    "closed": "Доступ к заданию закрыт",
    "conflict": "Эта попытка уже отправлена или база пока не готова. Обновите страницу.",
    "version_conflict": "Черновик изменён в другой вкладке. Обновите страницу, чтобы не потерять изменения.",
    "rate_limited": "Сейчас выполняется слишком много запросов. Попробуйте через несколько секунд.",
    "idempotency_mismatch": "Страница устарела. Обновите её и запустите запрос ещё раз.",
    "submission_pending": "Отправка работы с этой базой ещё не завершена. Запустите запрос позже.",
}
# None значит, что текст ошибки команды уже понятен преподавателю
GRADE_REFUSALS = {
    "version_conflict": "Оценку уже изменили. Проверьте новую и сохраните ещё раз.",
    "validation": None,
    "conflict": "Сейчас эту работу оценить нельзя. Обновите страницу.",
}
PUBLISH_REFUSALS = {
    "validation": None,
    "version_conflict": "Материал уже изменили. Скопируйте свой текст и откройте страницу заново.",
    "conflict": None,
}
ASSIGNMENT_REFUSALS = {
    "validation": None,
    "version_conflict": "Задание уже изменили. Скопируйте свой текст и откройте страницу заново.",
    "conflict": "Адрес или место в серии уже заняты.",
}
SCHEDULE_REFUSALS = {
    "validation": None,
    "version_conflict": "Это уже изменили. Ниже действующие значения, проверьте их и сохраните ещё раз.",
}
SCHEDULE_FIELDS = (
    "group", "kind", "target", "opens_at", "closes_at", "expected_version",
    "due_at", "cutoff_at", "reason", "expected_number",
    "mode", "percent_per_day", "max_penalty", "cap_percent",
)  # fmt: skip
SANDBOX_RESULT = "workflows/sandbox_result.html"
SERVER_TROUBLE = "Учебный сервер сейчас не отвечает. Это не ошибка в запросе, попробуйте позже."
BAD_REQUEST = "Не получилось выполнить действие, проверьте запрос"
SESSION_GONE = "Сессия закрыта, незавершённая транзакция отменена. Запрос не выполнен."
SESSION_REFUSALS = {
    "closed": START_REFUSALS["closed"],
    "submission_pending": RUN_REFUSALS["submission_pending"],
    "conflict": "В сессии ещё выполняется запрос или база изменилась. Обновите страницу.",
    "rate_limited": "Свободных сессий сейчас нет, попробуйте позже. Запросы без сессии работают.",
    "unavailable": "Учебный сервер недоступен, попробуйте позже.",
}
SUBMIT_REFUSALS = {
    "closed": START_REFUSALS["closed"],
    "attempts_exhausted": START_REFUSALS["attempts_exhausted"],
    "conflict": "Состояние попытки изменилось. Обновите страницу.",
    "version_conflict": RUN_REFUSALS["version_conflict"],
    "idempotency_mismatch": "Содержимое отправки изменилось. Обновите страницу.",
    "too_late": "Срок приёма работы прошёл.",
    "session_open": "Завершите транзакцию SQL перед отправкой.",
    "unavailable": "Отправка работы на проверку пока не включена.",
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
def review_list(request, offering):
    page = request.GET.get("page", "1")
    number = int(page) if page.isdecimal() and len(page) < 6 else 0
    assignment = request.GET.get("assignment", "")
    return _student_page(
        request, "workflows/review_list.html", lambda actor: review.list_page(actor, offering, number, assignment)
    )


@require_GET
def review_submission(request, offering, submission):
    return _student_page(
        request,
        "workflows/review_submission.html",
        lambda actor: review.submission_page(actor, offering, submission),
    )


@require_POST
def review_grade(request, offering, submission):
    form = {name: request.POST.get(name, "") for name in ("final_score", "reason", "expected_number")}
    try:
        actor = replace(accounts.get_actor(request.session), client_addr=request.META.get("REMOTE_ADDR"))
        try:
            review.set_grade(actor, offering, submission, **form)
        except AppError as err:
            if err.code not in GRADE_REFUSALS:
                raise
            # после ошибки ввода номер остаётся прежним, иначе следующее сохранение затрёт чужую правку
            if err.code == "version_conflict" or not form["expected_number"].isdecimal():
                # балл за решение в поле итога потерял бы штраф за опоздание
                if form["expected_number"] == "0":
                    form["final_score"] = ""
                form["expected_number"] = ""
            context = review.submission_page(actor, offering, submission)
            context |= {"form": form, "error": GRADE_REFUSALS[err.code] or str(err)}
            status = 409 if err.code == "version_conflict" else 422
            return render(request, "workflows/review_submission.html", context, status=status)
    except AppError as err:
        if err.code == "unauthenticated":
            return redirect("identity:login")
        if err.code == "forbidden":
            raise PermissionDenied from err
        raise Http404 from err
    return redirect("workflows:review_submission", offering, submission)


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
@never_cache
def lecture_file(request, offering, lecture, file):
    try:
        actor = replace(accounts.get_actor(request.session), client_addr=request.META.get("REMOTE_ADDR"))
        ref, content = access.download(actor, access.attachment_token(actor, offering, lecture, file))
    except AppError as err:
        return _refusal(err)
    response = HttpResponse(content, content_type=ref.content_type)
    # всегда скачивание: в браузере файл не открывается
    response["Content-Disposition"] = content_disposition_header(True, ref.name)
    return response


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


@require_POST
def reset(request, offering, assignment):
    value = request.POST.get("generation", "")
    # не число и слишком длинное значение отклоняются как чужое поколение
    generation = int(value) if value.isdecimal() and len(value) < 10 else 0
    try:
        actor = accounts.get_actor(request.session)
        practices.reset_database(actor, offering, assignment, generation, request.POST.get("confirm_late"))
    except AppError as err:
        if err.code == "unauthenticated":
            return redirect("identity:login")
        if err.code in ("not_found", "forbidden"):
            raise Http404 from err
        page = practices.practice_page(actor, offering, assignment)
        if isinstance(err, practices.LateRunUnconfirmed):
            page["late_reset"] = err.risk
        else:
            page["error"] = RESET_REFUSALS.get(err.code, "Не удалось сбросить базу, попробуйте ещё раз")
        return render(request, "workflows/practice.html", page, status=409)
    return redirect("workflows:practice", offering, assignment)


@require_GET
def state(request, offering, assignment):
    try:
        database = practices.database_state(accounts.get_actor(request.session), offering, assignment)
    except AppError as err:
        if err.code == "unauthenticated":
            return _sign_in_fragment()
        raise Http404 from err
    context = {"database": database, "offering": offering, "assignment": assignment}
    response = render(request, "workflows/practice_state.html", context)
    if database != "preparing":
        response["HX-Refresh"] = "true"
    return response


def _sign_in_fragment():
    # обычный редирект htmx вставил бы страницу входа внутрь блока
    return HttpResponse(status=204, headers={"HX-Redirect": reverse("identity:login")})


def _fragment(request, build, template="workflows/practice_result.html"):
    """Ожидаемый отказ приходит обычным ответом: htmx не вставляет ответы 4xx."""
    try:
        actor = replace(accounts.get_actor(request.session), client_addr=request.META.get("REMOTE_ADDR"))
        context = build(actor)
    except AppError as err:
        if err.code == "unauthenticated":
            return _sign_in_fragment()
        if err.code in ("not_found", "forbidden"):
            raise Http404 from err
        context = {"error": RUN_REFUSALS.get(err.code, BAD_REQUEST)}
    return render(request, template, context)


def _sql(request):
    return request.POST.get("sql", "").replace("\r\n", "\n")


def _revision(request):
    value = request.POST.get("revision", "")
    # int() падает на тысячах цифр
    return int(value) if value.isascii() and value.isdigit() and len(value) <= 9 else None


@require_POST
def draft(request, offering, assignment):
    def build(actor):
        revision = practices.save_draft(actor, offering, assignment, _sql(request), _revision(request))
        return {"saved": True, "revision": revision}

    return _fragment(request, build)


@require_POST
def run(request, offering, assignment):
    def build(actor):
        sql, revision = _sql(request), _revision(request)
        key, confirmed = request.POST.get("key", ""), request.POST.get("confirm_late")
        # новый ключ нужен форме и после отказа запуска
        context = {"key": uuid4()}
        session = request.POST.get("session") or None
        if not sql.strip():
            return context | {"error": "Введите запрос"}
        try:
            context["revision"] = practices.prepare_run(actor, offering, assignment, sql, revision, key, confirmed)
            ref = practices.run_sql(actor, offering, assignment, sql, key, session)
        except practices.LateRunUnconfirmed as err:
            return context | {"late_run": err.risk, "offering": offering, "assignment": assignment}
        except AppError as err:
            if err.code in ("unauthenticated", "forbidden", "not_found"):
                raise
            # после сохранения черновика version_conflict значит смену поколения базы, до него чужую ревизию
            refusals = RUN_REFUSALS
            if "revision" in context:
                refusals = refusals | {"version_conflict": "База задания обновилась. Обновите страницу."}
            if err.code == "session_gone":
                gone = {"session_closed": True, "offering": offering, "assignment": assignment}
                return context | gone | {"error": SESSION_GONE}
            error = refusals.get(err.code, BAD_REQUEST)
            if err.code == "submission_pending" and "revision" not in context:
                error += " Текст запроса не сохранён."
            return context | {"error": error}
        return context | _result_context(offering, assignment, ref)

    return _fragment(request, build)


@require_POST
def open_session(request, offering, assignment):
    def build(actor):
        return practices.open_session(actor, offering, assignment)

    return _session_block(request, offering, assignment, build)


@require_POST
def close_session(request, offering, assignment):
    session = request.POST.get("session", "")

    def build(actor):
        practices.close_session(actor, offering, assignment, session)

    # после отказа сессия может быть ещё открыта, кнопка закрытия остаётся
    return _session_block(request, offering, assignment, build, keep={"uuid": session})


def _session_block(request, offering, assignment, build, keep=None):
    try:
        context = {"session": build(accounts.get_actor(request.session))}
    except AppError as err:
        if err.code == "unauthenticated":
            return _sign_in_fragment()
        if err.code in ("not_found", "forbidden"):
            raise Http404 from err
        context = {"session": keep, "error": SESSION_REFUSALS.get(err.code, BAD_REQUEST)}
    context |= {"offering": offering, "assignment": assignment, "session_ttl": settings.EXECUTION["session_ttl"]}
    return render(request, "workflows/practice_session.html", context)


@require_GET
def result(request, offering, assignment, execution):
    def build(actor):
        return _result_context(offering, assignment, practices.result(actor, offering, assignment, execution))

    return _fragment(request, build)


@require_POST
def submit(request, offering, assignment):
    try:
        actor = replace(accounts.get_actor(request.session), client_addr=request.META.get("REMOTE_ADDR"))
        attempt = UUID(request.POST.get("attempt", ""))
        revision = _revision(request)
        if request.POST.get("revision") and not revision:
            raise ValueError("invalid revision")
        sql = _sql(request)
        # отправка необратима и тратит попытку
        if not sql.strip():
            error = "Введите запрос"
        else:
            key, generation = request.POST.get("submit_key", ""), request.POST.get("generation")
            practices.submit(actor, offering, assignment, attempt, sql, revision, key, generation)
            return HttpResponse(headers={"HX-Refresh": "true"})
    except ValueError:
        error = BAD_REQUEST
    except AppError as err:
        if err.code == "unauthenticated":
            return _sign_in_fragment()
        if err.code in ("not_found", "forbidden"):
            raise Http404 from err
        error = SUBMIT_REFUSALS.get(err.code, BAD_REQUEST)
    return render(request, "workflows/practice_result.html", {"error": error})


@require_GET
def submission(request, offering, assignment):
    try:
        status = practices.submission_status(accounts.get_actor(request.session), offering, assignment)
    except AppError as err:
        if err.code == "unauthenticated":
            return _sign_in_fragment()
        raise Http404 from err
    response = render(
        request,
        "workflows/practice_submission.html",
        {"submission": status, "offering": offering, "assignment": assignment},
    )
    if request.GET.get("sending") == "1" and not status["sending"]:
        response["HX-Refresh"] = "true"
    return response


def _result_context(offering, assignment, ref):
    context = {"offering": offering, "assignment": assignment, "execution": ref}
    if ref.result:
        context["rows"] = practices.table(ref)
    return context


@require_GET
def sandbox_page(request, offering):
    engine = request.GET.get("engine", POSTGRESQL)
    return _student_page(request, "workflows/sandbox.html", lambda actor: sandbox.page(actor, offering, engine))


@require_GET
def sandbox_state(request, offering):
    engine = request.GET.get("engine", POSTGRESQL)
    try:
        database = sandbox.database_state(accounts.get_actor(request.session), offering, engine)
    except AppError as err:
        if err.code == "unauthenticated":
            return _sign_in_fragment()
        raise Http404 from err
    if database == "preparing":
        return render(request, "workflows/sandbox_state.html", {"offering": offering, "engine": engine})
    # готовую или недоступную базу страница показывает целиком
    return HttpResponse(status=200, headers={"HX-Refresh": "true"})


@require_POST
def sandbox_run(request, offering):
    engine = request.POST.get("engine", POSTGRESQL)

    def build(actor):
        sql, key = _sql(request), request.POST.get("key", "")
        # новый ключ нужен форме и после отказа запуска
        context = {"key": uuid4(), "offering": offering}
        if not sql.strip():
            return context | {"error": "Введите запрос"}
        try:
            ref = sandbox.run_sql(actor, offering, engine, sql, key)
        except sandbox.NotReady:
            return context | {"error": "База песочницы ещё готовится или недоступна. Обновите страницу."}
        except AppError as err:
            if err.code in ("unauthenticated", "forbidden", "not_found"):
                raise
            # ошибка ввода и сбой сервера звучат по-разному
            fallback = BAD_REQUEST if err.code == "validation" else SERVER_TROUBLE
            return context | {"error": RUN_REFUSALS.get(err.code, fallback)}
        return context | _sandbox_result(offering, ref)

    return _fragment(request, build, SANDBOX_RESULT)


@require_GET
def sandbox_result(request, offering, execution):
    def build(actor):
        return _sandbox_result(offering, sandbox.result(actor, offering, execution))

    return _fragment(request, build, SANDBOX_RESULT)


def _sandbox_result(offering, ref):
    url = reverse("workflows:sandbox_result", args=[offering, ref.uuid])
    context = {"offering": offering, "execution": ref, "result_url": url}
    if ref.result:
        context["rows"] = sandbox.table(ref)
    return context


@require_GET
def materials(request):
    return _student_page(request, "workflows/materials.html", authoring.home_page)


@require_GET
def materials_course(request, course):
    return _student_page(request, "workflows/materials_course.html", lambda actor: authoring.course_page(actor, course))


@require_http_methods(["GET", "POST"])
def materials_package(request, course):
    status, extra = 200, {}
    try:
        actor = replace(accounts.get_actor(request.session), client_addr=request.META.get("REMOTE_ADDR"))
        page = packaging.page(actor, course)
        if request.method == "POST":
            data = packaging.read(request.FILES.get("package"))
            if data is None:
                extra, status = {"error": "Выберите файл пакета."}, 422
            else:
                try:
                    number, known = packaging.publish(actor, course, data)
                    mark = "exists" if known else "published"
                    return redirect(f"{reverse('workflows:materials_package', args=[course])}?{mark}={number}")
                except packaging.PackageRejected as err:
                    extra, status = packaging.report(err), 422
                except packaging.Conflict:
                    extra, status = {"error": "Номер релиза должен быть выше последнего опубликованного."}, 409
                except AppError as err:
                    if err.code not in PACKAGE_REFUSALS:
                        raise
                    extra, status = {"error": f"Пакет не опубликован: {err}"}, PACKAGE_REFUSALS[err.code]
        page |= {"published": _number(request.GET.get("published")), "exists": _number(request.GET.get("exists"))}
    except AppError as err:
        return _refusal(err)
    return render(request, "workflows/package_form.html", page | extra, status=status)


@require_GET
def materials_articles(request):
    return _student_page(request, "workflows/materials_articles.html", authoring.articles_page)


@require_http_methods(["GET", "POST"])
def new_lecture(request, course):
    build = lambda actor: authoring.lecture_form(actor, course=course)  # noqa: E731
    return _material_form(request, build, authoring.publish_lecture, "workflows:edit_lecture")


@require_http_methods(["GET", "POST"])
def edit_lecture(request, lecture):
    build = lambda actor: authoring.lecture_form(actor, lecture=lecture)  # noqa: E731
    return _material_form(request, build, authoring.publish_lecture, "workflows:edit_lecture")


@require_http_methods(["GET", "POST"])
def new_article(request):
    return _material_form(request, authoring.article_form, authoring.publish_article, "workflows:edit_article")


@require_http_methods(["GET", "POST"])
def edit_article(request, article):
    build = lambda actor: authoring.article_form(actor, article)  # noqa: E731
    return _material_form(request, build, authoring.publish_article, "workflows:edit_article")


@require_GET
def materials_templates(request):
    def build(actor):
        flags = {"saved": "saved" in request.GET, "exists": "exists" in request.GET}
        return templating.list_page(actor) | flags

    return _student_page(request, "workflows/materials_templates.html", build)


@require_http_methods(["GET", "POST"])
def new_template(request):
    form = {
        "title": request.POST.get("title", ""),
        "engine": request.POST.get("engine", "postgresql"),
        "script": request.POST.get("script", ""),
    }
    # браузер шлёт переводы строк как CRLF
    form["script"] = form["script"].replace("\r\n", "\n")
    error, status = "", 200
    try:
        actor = replace(accounts.get_actor(request.session), client_addr=request.META.get("REMOTE_ADDR"))
        # права те же, что у списка: чужому форму не показываем
        if not templating.list_page(actor)["can_edit"]:
            raise PermissionDenied
        if request.method == "POST":
            try:
                done = "saved" if templating.create(actor, form["title"], form["script"], form["engine"]) else "exists"
                return redirect(f"{reverse('workflows:materials_templates')}?{done}=1")
            except AppError as err:
                if err.code != "validation":
                    raise
                error, status = str(err), 422
    except AppError as err:
        return _refusal(err)
    return render(request, "workflows/template_form.html", {"form": form, "error": error}, status=status)


@require_POST
def check_template(request, template):
    try:
        actor = replace(accounts.get_actor(request.session), client_addr=request.META.get("REMOTE_ADDR"))
        templating.recheck(actor, template)
    except AppError as err:
        return _refusal(err)
    return redirect("workflows:materials_templates")


@require_GET
def materials_assignments(request, course):
    return _student_page(
        request, "workflows/materials_assignments.html", lambda actor: assigning.list_page(actor, course)
    )


@require_POST
def new_series(request, course):
    try:
        actor = replace(accounts.get_actor(request.session), client_addr=request.META.get("REMOTE_ADDR"))
        try:
            assigning.add_series(actor, course, request.POST.get("title", ""))
        except AppError as err:
            if err.code != "validation":
                raise
            page = assigning.list_page(actor, course) | {"error": str(err)}
            return render(request, "workflows/materials_assignments.html", page, status=422)
    except AppError as err:
        return _refusal(err)
    return redirect("workflows:materials_assignments", course)


@require_http_methods(["GET", "POST"])
def new_assignment(request, course):
    return _assignment_form(request, lambda actor: assigning.form_page(actor, course=course))


@require_http_methods(["GET", "POST"])
def edit_assignment(request, assignment):
    return _assignment_form(request, lambda actor: assigning.form_page(actor, assignment=assignment))


def _assignment_form(request, build):
    status = 200
    try:
        actor = replace(accounts.get_actor(request.session), client_addr=request.META.get("REMOTE_ADDR"))
        page = build(actor)
        page["published"] = "published" in request.GET
        if request.method == "POST":
            form = {name: request.POST.get(name, "") for name in page["form"]}
            # браузер шлёт переводы строк как CRLF
            form["statement"] = form["statement"].replace("\r\n", "\n")
            page |= {"form": form, "published": False, "manual": "manual" in request.POST}
            try:
                if request.POST.get("action") != "publish":
                    page["preview"] = assigning.preview(actor, form["statement"])
                else:
                    done = assigning.publish(actor, page, request.FILES.get("criteria"), page["manual"])
                    return redirect(reverse("workflows:edit_assignment", args=[done]) + "?published=1")
            except AppError as err:
                if err.code not in ASSIGNMENT_REFUSALS:
                    raise
                page["error"] = ASSIGNMENT_REFUSALS[err.code] or str(err)
                status = 422 if err.code == "validation" else 409
    except AppError as err:
        return _refusal(err)
    return render(request, "workflows/assignment_form.html", page, status=status)


# отказы соседних модулей при публикации: показываем на странице, остальное это сбой
PACKAGE_REFUSALS = {"validation": 422, "conflict": 409, "rate_limited": 429}


def _number(value):
    """Номер релиза из адреса: показываем только короткое число, чужой текст на странице не нужен."""
    return value if value and value.isascii() and value.isdigit() and len(value) <= 6 else ""


def _refusal(err):
    if err.code == "unauthenticated":
        return redirect("identity:login")
    if err.code == "forbidden":
        raise PermissionDenied from err
    raise Http404 from err


def _material_form(request, build, publish, done):
    status = 200
    try:
        actor = replace(accounts.get_actor(request.session), client_addr=request.META.get("REMOTE_ADDR"))
        page = build(actor)
        page["published"] = "published" in request.GET
        if request.method == "POST":
            form = {name: request.POST.get(name, "") for name in page["form"]}
            # браузер шлёт переводы строк как CRLF
            form["markdown"] = form["markdown"].replace("\r\n", "\n")
            page |= {"form": form, "published": False}
            page |= {"keep": request.POST.getlist("keep"), "uploads": request.FILES.getlist("files")}
            try:
                if request.POST.get("action") != "publish":
                    page["preview"] = authoring.preview(actor, form["markdown"])
                else:
                    return redirect(reverse(done, args=[publish(actor, page)]) + "?published=1")
            except AppError as err:
                if err.code not in PUBLISH_REFUSALS:
                    raise
                page["error"] = PUBLISH_REFUSALS[err.code] or str(err)
                status = 422 if err.code == "validation" else 409
    except AppError as err:
        return _refusal(err)
    return render(request, "workflows/material_form.html", page, status=status)


@require_GET
def teaching_schedule(request, offering):
    def build(actor):
        context = schedule.page(actor, offering, request.GET.get("group", ""))
        return context | {"saved": "saved" in request.GET}

    return _student_page(request, "workflows/schedule.html", build)


@require_POST
def schedule_availability(request, offering):
    return _schedule_change(request, offering, schedule.set_access)


@require_POST
def schedule_deadline(request, offering):
    return _schedule_change(request, offering, schedule.set_deadline)


@require_POST
def schedule_late_policy(request, offering):
    return _schedule_change(request, offering, schedule.set_late_policy)


def _schedule_change(request, offering, change):
    form = {name: request.POST.get(name, "") for name in SCHEDULE_FIELDS}
    try:
        actor = replace(accounts.get_actor(request.session), client_addr=request.META.get("REMOTE_ADDR"))
        try:
            change(actor, offering, form)
        except AppError as err:
            if err.code not in SCHEDULE_REFUSALS:
                raise
            context = schedule.page(actor, offering, form["group"])
            context["error"] = SCHEDULE_REFUSALS[err.code] or str(err)
            status = 409 if err.code == "version_conflict" else 422
            return render(request, "workflows/schedule.html", context, status=status)
    except AppError as err:
        if err.code == "unauthenticated":
            return redirect("identity:login")
        if err.code == "forbidden":
            raise PermissionDenied from err
        raise Http404 from err
    query = urlencode({"group": form["group"], "saved": 1})
    return redirect(f"{reverse('workflows:teaching_schedule', args=[offering])}?{query}")
