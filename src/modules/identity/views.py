from uuid import uuid4

from django.contrib.auth import login as start_session
from django.contrib.auth import logout as end_session
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods, require_POST

from modules.identity import commands, queries
from modules.identity.exceptions import Unauthenticated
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
