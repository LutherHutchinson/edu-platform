from dataclasses import replace
from uuid import uuid4

from django.contrib.auth import login as start_session
from django.contrib.auth import logout as end_session
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from modules.audit import queries as audit
from modules.audit.contracts import USER, ObjectRef
from modules.identity import commands, queries
from modules.identity.exceptions import Conflict, Unauthenticated, ValidationError
from modules.identity.models import User
from shared.actor import ActorContext
from shared.errors import AppError

# тексты без подробностей: по ним нельзя узнать, есть ли учётная запись
ERRORS = {
    "unauthenticated": (401, "Неверные данные для входа"),
    "forbidden": (403, "Действие запрещено"),
    "conflict": (409, "Действие сейчас невозможно"),
    "validation": (422, None),
    "rate_limited": (429, "Слишком много попыток, повторите позже"),
}

LABELS = {
    "user.registered": "Регистрация",
    "user.authenticated": "Вход",
    "password.reset_issued": "Выдана ссылка сброса пароля",
    "password.reset_used": "Пароль изменён по ссылке",
    "password.changed": "Пароль изменён",
}


@sensitive_post_parameters("password")
@require_http_methods(["GET", "POST"])
def register(request):
    if request.method == "GET":
        return _page(request, "register")
    try:
        commands.register(
            _guest(request), _field(request, "email"), _field(request, "password"), _field(request, "full_name")
        )
    except AppError as err:
        return _page(request, "register", error=err)
    return _page(request, "register", done=True)


@sensitive_post_parameters("password", "totp")
@require_http_methods(["GET", "POST"])
def login(request):
    if request.method == "GET":
        return _page(request, "login", user=_current_user(request))
    try:
        data = commands.authenticate(
            _guest(request), _field(request, "email"), _field(request, "password"), _field(request, "totp")
        )
    except AppError as err:
        return _page(request, "login", error=err)
    start_session(request, User.objects.get(uuid=data.user_uuid))
    request.session.update(data.to_session())
    return redirect("identity:login")


@require_POST
def logout(request):
    end_session(request)
    return redirect("identity:login")


@never_cache
@sensitive_post_parameters("password")
@require_http_methods(["GET", "POST"])
def enroll(request):
    if request.method == "GET":
        return _page(request, "totp")
    try:
        enrollment = commands.enroll_totp(_guest(request), _field(request, "email"), _field(request, "password"))
    except AppError as err:
        return _page(request, "totp", error=err)
    return _page(request, "totp_confirm", enrollment=enrollment)


@sensitive_post_parameters("password", "totp")
@require_http_methods(["GET", "POST"])
def confirm(request):
    if request.method == "GET":
        return _page(request, "totp_confirm")
    try:
        commands.confirm_totp(
            _guest(request), _field(request, "email"), _field(request, "password"), _field(request, "totp")
        )
    except AppError as err:
        return _page(request, "totp_confirm", error=err)
    return _page(request, "totp_confirm", done=True)


@never_cache
@sensitive_post_parameters("password", "password2", "token")
@require_http_methods(["GET", "POST"])
def reset(request):
    """Токен идёт в query и теле, не в пути: django.request пишет путь 4xx-ответов в лог."""
    if request.method == "GET":
        return _quiet(_page(request, "reset", token=request.GET.get("token", "")))
    token = _field(request, "token")
    try:
        if _field(request, "password") != _field(request, "password2"):
            raise ValidationError("пароли не совпадают")
        commands.reset_password(_guest(request), token, _field(request, "password"))
    except Conflict:
        res = render(
            request, "identity/reset.html", {"error": "Ссылка недействительна или уже использована"}, status=409
        )
        return _quiet(res)
    except ValidationError as err:
        return _quiet(_page(request, "reset", error=err, token=token))
    return _quiet(_page(request, "reset_done"))


@require_GET
def events(request):
    return redirect("identity:settings")


@never_cache
@require_GET
def profile(request):
    try:
        actor = queries.get_actor(request.session)
    except Unauthenticated:
        return _sign_in_again(request)
    return _page(request, "profile", user=User.objects.get(uuid=actor.user_uuid))


@never_cache
@require_GET
def settings_page(request):
    try:
        actor = queries.get_actor(request.session)
    except Unauthenticated:
        return _sign_in_again(request)
    return _settings(request, actor, changed="changed" in request.GET)


@sensitive_post_parameters("current", "new", "repeat", "totp")
@never_cache
@require_POST
def password(request):
    try:
        actor = replace(queries.get_actor(request.session), client_addr=request.META.get("REMOTE_ADDR"))
    except Unauthenticated:
        return _sign_in_again(request)
    new = _field(request, "new")
    try:
        if new != _field(request, "repeat"):
            raise ValidationError("новые пароли не совпадают")
        epoch = commands.change_password(actor, _field(request, "current"), new, _field(request, "totp"))
    except Unauthenticated:
        return _sign_in_again(request)
    except AppError as err:
        return _settings(request, actor, error=err)
    ends = _session_end(request.session)
    request.session.cycle_key()
    request.session["session_epoch"] = epoch
    # без этого сохранение сессии начало бы её срок заново
    request.session.set_expiry(ends)
    return redirect(f"{reverse('identity:settings')}?changed=1")


def _session_end(session):
    # get_expiry_date считает срок от текущего момента, настоящий конец есть только в базе
    return session.get_model_class().objects.get(session_key=session.session_key).expire_date


def _sign_in_again(request):
    return render(request, "identity/login.html", {"error": "Войдите, чтобы продолжить"}, status=401)


def _settings(request, actor, error=None, changed=False):
    rows = audit.events_for(actor, ObjectRef(USER, actor.user_uuid))
    # служебные действия студенту не показываются
    shown = [e for e in rows if e.action in LABELS]
    passwords = [e.occurred_at for e in shown if e.action in ("password.changed", "password.reset_used")]
    return _page(
        request,
        "settings",
        error=error,
        changed=changed,
        user=User.objects.get(uuid=actor.user_uuid),
        password_changed_at=passwords[-1] if passwords else None,
        # сброс пароля выделяем: студент должен заметить, если ссылку выдали без его просьбы
        events=[(e.occurred_at, LABELS[e.action], e.action.startswith("password.")) for e in shown],
    )


def _quiet(response):
    response["Referrer-Policy"] = "no-referrer"
    return response


def _guest(request):
    return ActorContext(user_uuid=None, correlation_id=uuid4(), client_addr=request.META.get("REMOTE_ADDR"))


def _field(request, name):
    return request.POST.get(name, "")


def _current_user(request):
    try:
        actor = queries.get_actor(request.session)
    except Unauthenticated:
        return None
    return User.objects.get(uuid=actor.user_uuid)


def _page(request, name, error=None, **context):
    status = 200
    if error:
        status, text = ERRORS[error.code]
        context["error"] = text or str(error)
    return render(request, f"identity/{name}.html", context, status=status)
