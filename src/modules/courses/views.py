from dataclasses import replace
from datetime import timedelta
from functools import wraps
from uuid import UUID

from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from modules.academic_structure import queries as academic
from modules.courses import commands, queries
from modules.courses.exceptions import NotFound, ValidationError
from modules.courses.models import InviteCode, JoinRequest
from modules.identity import queries as identity
from shared.errors import AppError

MAX_HOURS = 24 * 366
ERRORS = {
    "unauthenticated": (401, "Войдите, чтобы продолжить"),
    "forbidden": (403, "Действие запрещено"),
    "not_found": (404, "Не найдено"),
    "conflict": (409, "Действие сейчас невозможно"),
    "validation": (422, None),
    "rate_limited": (429, "Слишком много попыток, повторите позже"),
}
REFUSALS = {
    "not_found": "не найдена",
    "conflict": "не подтверждена: уже решена, поток закрыт или студент состоит в другой группе",
}


def page(view):
    """Передаёт view контекст из сессии и превращает ошибки команд в страницу."""

    @wraps(view)
    def run(request, **kwargs):
        try:
            actor = replace(identity.get_actor(request.session), client_addr=request.META.get("REMOTE_ADDR"))
            return view(request, actor, **kwargs)
        except AppError as err:
            status, text = ERRORS[err.code]
            back = "courses:teaching" if request.path.startswith("/teaching") else "courses:join"
            return _render(request, "error", status=status, error=text or str(err), code=err.code, back=back)

    return run


@sensitive_post_parameters("code")
@require_http_methods(["GET", "POST"])
@page
def join(request, actor):
    sent = request.method == "POST"
    if sent:
        commands.request_join(actor, request.POST.get("code", ""))
    mine = queries.my_requests(actor)
    groups = _by_uuid(academic.get_groups(actor, [r.group_uuid for r in mine]))
    rows = [(r, groups[r.group_uuid]) for r in mine]
    return _render(request, "join", rows=rows, sent=sent)


@require_GET
@page
def teaching(request, actor):
    return _render(request, "teaching", offerings=queries.teaching_offerings(actor))


@require_GET
@page
def offering(request, actor, offering):
    return _offering(request, actor, offering)


# код показывается один раз и не должен остаться в кеше
@never_cache
@require_POST
@page
def create_invite(request, actor, offering):
    group = _uuid(request.POST.get("group"))
    hours = _number(request.POST.get("hours"))
    if not 1 <= hours <= MAX_HOURS:
        raise ValidationError(f"срок действия от 1 до {MAX_HOURS} часов")
    uses = request.POST.get("max_uses", "").strip()
    expires_at = timezone.now() + timedelta(hours=hours)
    invite = commands.create_invite(actor, offering, group, expires_at, _number(uses) if uses else None)
    return _offering(request, actor, offering, invite=invite)


@require_POST
@page
def disable_invite(request, actor, offering, invite):
    _same_offering(InviteCode, [invite], offering)
    commands.disable_invite(actor, invite)
    return redirect("courses:offering", offering=offering)


@require_POST
@page
def approve(request, actor, offering):
    chosen = [_uuid(value) for value in request.POST.getlist("request")]
    if not chosen:
        raise ValidationError("отметьте хотя бы одну заявку")
    _same_offering(JoinRequest, chosen, offering)
    names = {r.uuid: r.full_name for r in queries.pending_requests(actor, offering)}
    results = [
        (names.get(d.request_uuid, d.request_uuid), REFUSALS.get(d.error, d.error))
        for d in commands.approve_join(actor, chosen)
    ]
    return _offering(request, actor, offering, results=results)


@require_POST
@page
def reject(request, actor, offering):
    chosen = _uuid(request.POST.get("request"))
    _same_offering(JoinRequest, [chosen], offering)
    commands.reject_join(actor, chosen)
    return redirect("courses:offering", offering=offering)


def _offering(request, actor, uuid, **context):
    found = next((o for o in queries.teaching_offerings(actor) if o.uuid == uuid), None)
    if found is None:
        raise NotFound("offering not found")
    groups = _by_uuid(found.groups)
    return _render(
        request,
        "offering",
        offering=found,
        invites=[(i, groups[i.group_uuid]) for i in queries.offering_invites(actor, uuid)],
        pending=[(r, groups[r.group_uuid]) for r in queries.pending_requests(actor, uuid)],
        max_hours=MAX_HOURS,
        **context,
    )


def _same_offering(model, uuids, offering):
    # команды проверяют область по объекту, а адрес не должен показывать другой поток
    if model.objects.filter(uuid__in=uuids).exclude(offering__uuid=offering).exists():
        raise NotFound("not found")


def _by_uuid(items):
    return {item.uuid: item for item in items}


def _uuid(value):
    try:
        return UUID(value)
    except (TypeError, ValueError) as err:
        raise ValidationError("неверный идентификатор") from err


def _number(value):
    try:
        return int(value)
    except (TypeError, ValueError) as err:
        raise ValidationError("укажите целое число") from err


def _render(request, name, status=200, **context):
    return render(request, f"courses/{name}.html", context, status=status)
