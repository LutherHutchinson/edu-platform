"""Представления курсового проекта: страницы студента и преподавателя."""

from dataclasses import replace
from datetime import datetime
from uuid import UUID, uuid4

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from modules.identity import queries as accounts
from modules.projects import commands, queries
from shared.errors import AppError, ValidationError
from workflows import course_project, practice, project_review, project_sql

STUDENT_PAGE = "workflows/project.html"
TEACHER_LIST = "workflows/project_teaching.html"
TEACHER_CARD = "workflows/project_card.html"
STATUS = {
    "validation": 422,
    "conflict": 409,
    "session_open": 409,
    "snapshot_damaged": 409,
    "busy": 409,
    "unavailable": 409,
    "rate_limited": 429,
}
CONFLICT = "Действие сейчас недоступно. Обновите страницу и попробуйте ещё раз."
GENERIC = {
    "conflict": CONFLICT,
    "busy": CONFLICT,
    "session_open": "В базе открыта незавершённая транзакция. Завершите её и повторите.",
    "snapshot_damaged": "Контрольная точка повреждена, восстановить её нельзя. База проекта не изменилась.",
    "unavailable": "Сервис временно недоступен. Попробуйте позже.",
    "rate_limited": "Слишком много запросов. Попробуйте через несколько секунд.",
}
CONTEXT_FIELDS = ("context", "reason")
TOPIC_LOCKED = "Тема уже подтверждена преподавателем, выбрать другую нельзя."
CHECKPOINT_BUSY = "Нельзя создать точку: база занята или достигнут предел в 10 точек."
RESTORE_BUSY = "Нельзя восстановить: база занята, готовится или заморожена."
SUBMIT_BUSY = "Нельзя сдать этап: база занята или этап уже закрыт."
STAGE_TAKEN = "Этап с таким порядком уже есть."
SQL_RESULT = "workflows/project_sql_result.html"
SQL_SESSION = "workflows/project_session.html"
SQL_REFUSALS = {
    "validation": "Не получилось выполнить действие, проверьте запрос.",
    "conflict": "База проекта занята или ещё не готова. Повторите через несколько секунд.",
    "version_conflict": "База проекта сменилась после восстановления, запрос не выполнен. Обновите страницу.",
    "session_gone": "Сессия закрыта, незавершённая транзакция отменена. Запрос не выполнен.",
    "rate_limited": "Сейчас выполняется слишком много запросов. Попробуйте через несколько секунд.",
    "idempotency_mismatch": "Этот запуск уже был с другим запросом. Нажмите «Выполнить» ещё раз.",
}
SESSION_REFUSALS = {
    "conflict": "В сессии ещё выполняется запрос или база занята. Повторите через несколько секунд.",
    "version_conflict": "База проекта сменилась после восстановления. Обновите страницу.",
    "rate_limited": "Свободных сессий сейчас нет, попробуйте позже. Запросы без сессии работают.",
}
SERVER_TROUBLE = "Учебный сервер сейчас не отвечает. Попробуйте позже."


def _actor(request):
    return replace(accounts.get_actor(request.session), client_addr=request.META.get("REMOTE_ADDR"))


def _refuse(request, err):
    if err.code == "unauthenticated":
        return redirect("identity:login")
    if err.code == "forbidden":
        raise PermissionDenied from err
    raise Http404 from err


def _page(request, template, build):
    try:
        context = build(_actor(request))
    except AppError as err:
        return _refuse(request, err)
    return render(request, template, context)


def _act(request, template, build, act, back, form=None, conflict=None):
    """Выполняет действие; успех ведёт на страницу, отказ показывает её же с сообщением."""
    try:
        actor = _actor(request)
        try:
            act(actor)
        except AppError as err:
            if err.code not in STATUS:
                raise
            context = build(actor) | {"error": _message(err, conflict), "form": form or {}}
            return render(request, template, context, status=STATUS[err.code])
    except AppError as err:
        return _refuse(request, err)
    return redirect(back)


def _message(err, conflict):
    if err.code == "validation":
        return str(err)
    return conflict if err.code == "conflict" and conflict else GENERIC[err.code]


def _uuid(text, what):
    try:
        return UUID(text)
    except ValueError as err:
        raise ValidationError(f"{what}: выберите значение из списка") from err


def _position(text):
    if not text.isdecimal() or len(text) > 3:
        raise ValidationError("порядок этапа: целое число от 1 до 100")
    return int(text)


def _due(text):
    if not text:
        return None
    try:
        return timezone.make_aware(datetime.strptime(text, "%Y-%m-%dT%H:%M"))
    except ValueError as err:
        raise ValidationError("срок этапа: дата и время") from err


def _student(request, offering, act, form=None, conflict=None):
    def build(actor):
        return course_project.page(actor, offering)

    back = reverse("workflows:project", args=[offering])
    return _act(request, STUDENT_PAGE, build, act, back, form, conflict)


@require_GET
def project(request, offering):
    return _page(request, STUDENT_PAGE, lambda actor: course_project.page(actor, offering))


@require_POST
def project_open(request, offering):
    return _student(request, offering, lambda actor: commands.open_project(actor, offering))


def _own(actor, offering):
    found = queries.my_project(actor, offering)
    if found is None:
        raise ValidationError("проект ещё не начат")
    return found


@require_POST
def project_topic(request, offering):
    def act(actor):
        commands.choose_topic(actor, _own(actor, offering).uuid, _uuid(request.POST.get("topic", ""), "тема"))

    return _student(request, offering, act, conflict=TOPIC_LOCKED)


@require_POST
def project_environment(request, offering):
    def act(actor):
        found = _own(actor, offering)
        course_project.refuse_substitution(actor, found, request.POST)
        commands.open_environment(actor, found.uuid, "postgresql")

    return _student(request, offering, act)


@require_POST
def project_checkpoint(request, offering):
    label = request.POST.get("label", "")

    def act(actor):
        commands.create_checkpoint(actor, _own(actor, offering).uuid, label)

    return _student(request, offering, act, {"label": label}, CHECKPOINT_BUSY)


@require_POST
def project_restore(request, offering, checkpoint):
    def act(actor):
        commands.restore_checkpoint(actor, _own(actor, offering).uuid, checkpoint)

    return _student(request, offering, act, conflict=RESTORE_BUSY)


@require_POST
def project_submit(request, offering, stage):
    note = request.POST.get("note", "")

    def act(actor):
        commands.submit_stage(actor, _own(actor, offering).uuid, stage, note)

    return _student(request, offering, act, {"stage": str(stage), "note": note}, SUBMIT_BUSY)


@require_GET
def project_sql_page(request, offering):
    return _page(request, "workflows/project_sql.html", lambda actor: project_sql.page(actor, offering))


def _fragment(request, template, build, refused):
    """Кусок страницы для htmx: отказ приходит обычным ответом, ответы 4xx он не вставляет."""
    try:
        context = build(_actor(request))
    except AppError as err:
        if err.code == "unauthenticated":
            # обычный редирект вставил бы страницу входа внутрь блока
            return HttpResponse(status=204, headers={"HX-Redirect": reverse("identity:login")})
        if err.code in ("not_found", "forbidden"):
            raise Http404 from err
        context = refused(err)
    return render(request, template, context)


def _generation(request):
    value = request.POST.get("generation", "")
    # int() падает на тысячах цифр
    return int(value) if value.isascii() and value.isdigit() and len(value) <= 9 else None


def _sql_outcome(offering, ref):
    url = reverse("workflows:project_sql_result", args=[offering, ref.uuid])
    return {"execution": ref, "result_url": url, "rows": practice.table(ref) if ref.result else ()}


@require_POST
def project_sql_run(request, offering):
    sql = request.POST.get("sql", "").replace("\r\n", "\n")
    key, session = request.POST.get("key", ""), request.POST.get("session") or None
    # новый ключ нужен форме и после отказа
    fresh = {"key": uuid4(), "offering": offering}

    def build(actor):
        if not sql.strip():
            return fresh | {"error": "Введите запрос"}
        ref = project_sql.run_sql(actor, offering, _generation(request), sql, key, session)
        return fresh | _sql_outcome(offering, ref)

    def refused(err):
        error = SQL_REFUSALS.get(err.code, SERVER_TROUBLE)
        return fresh | {"error": error, "session_closed": err.code == "session_gone"}

    return _fragment(request, SQL_RESULT, build, refused)


@require_GET
def project_sql_result(request, offering, execution):
    def build(actor):
        return _sql_outcome(offering, project_sql.result(actor, offering, execution))

    return _fragment(request, SQL_RESULT, build, lambda err: {"error": SERVER_TROUBLE})


@require_POST
def project_sql_session(request, offering):
    return _session(request, offering, lambda actor: project_sql.open_session(actor, offering))


@require_POST
def project_sql_session_close(request, offering):
    session = request.POST.get("session", "")

    def close(actor):
        project_sql.close_session(actor, offering, session)

    # после отказа сессия может быть ещё открыта, кнопка закрытия остаётся
    return _session(request, offering, close, keep={"uuid": session})


def _session(request, offering, act, keep=None):
    common = {"offering": offering, "session_ttl": settings.EXECUTION["session_ttl"]}

    def refused(err):
        return common | {"session": keep, "error": SESSION_REFUSALS.get(err.code, SERVER_TROUBLE)}

    return _fragment(request, SQL_SESSION, lambda actor: common | {"session": act(actor)}, refused)


def _teacher(request, offering, act, form=None, project=None, conflict=None):
    if project is None:
        template, back = TEACHER_LIST, reverse("workflows:teaching_projects", args=[offering])

        def build(actor):
            return project_review.list_page(actor, offering)
    else:
        template, back = TEACHER_CARD, reverse("workflows:teaching_project", args=[offering, project])

        def build(actor):
            return project_review.project_page(actor, offering, project)

    return _act(request, template, build, act, back, form, conflict)


def _on_card(request, offering, project, act):
    """Действие над проектом: поток из адреса должен содержать этот проект."""

    def checked(actor):
        project_review.require_project(actor, offering, project)
        act(actor)

    return _teacher(request, offering, checked, project=project)


@require_GET
def teaching_projects(request, offering):
    return _page(request, TEACHER_LIST, lambda actor: project_review.list_page(actor, offering))


@require_POST
def teaching_topic_add(request, offering):
    title = request.POST.get("title", "")

    def act(actor):
        commands.add_topic(actor, offering, title)

    return _teacher(request, offering, act, {"topic_title": title})


@require_POST
def teaching_stage_add(request, offering):
    form = {name: request.POST.get(name, "") for name in ("position", "title", "due_at")}

    def act(actor):
        commands.add_stage(actor, offering, _position(form["position"]), form["title"], _due(form["due_at"]))

    return _teacher(request, offering, act, form | {"stage_title": form["title"]}, conflict=STAGE_TAKEN)


@require_GET
def teaching_project(request, offering, project):
    return _page(request, TEACHER_CARD, lambda actor: project_review.project_page(actor, offering, project))


@require_POST
def teaching_topic_confirm(request, offering, project):
    return _on_card(request, offering, project, lambda actor: commands.confirm_topic(actor, project))


@require_POST
def teaching_context(request, offering, project):
    form = {name: request.POST.get(name, "") for name in CONTEXT_FIELDS}

    def act(actor):
        project_review.require_project(actor, offering, project)
        commands.assign_context(actor, project, form["context"], form["reason"])

    return _teacher(request, offering, act, form, project)


@require_POST
def teaching_stage_close(request, offering, project, stage):
    return _on_card(request, offering, project, lambda actor: commands.close_stage(actor, project, stage))
