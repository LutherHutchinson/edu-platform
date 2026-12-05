import time
from datetime import UTC, datetime

from django.conf import settings
from django.db import transaction
from django.db.models import F
from django.utils.crypto import salted_hmac

from modules.audit import commands as audit
from modules.audit.contracts import ObjectRef
from modules.identity.exceptions import RateLimited
from modules.identity.models import LoginThrottle


def reserve(actor, kind, value, limit):
    """Занимает попытку до проверки, чтобы параллельные запросы не делили последнюю."""
    return reserve_all(actor, [(kind, value, limit)])[0]


def reserve_all(actor, wanted):
    """По попытке в каждом счётчике (kind, value, limit); при отказе остаётся занятой только отказавшая."""
    taken = []
    # строки заняты до коммита: чужой запрос не увидит попытку, которая тут же вернётся
    with transaction.atomic():
        for kind, value, limit in wanted:
            pk, allowed = _take(actor, kind, value, limit)
            if not allowed:
                break
            taken.append(pk)
        else:
            return taken
        for pk in taken:
            refund(pk)
    raise RateLimited("too many attempts")


def _take(actor, kind, value, limit):
    # в таблице не должно быть email и адресов в открытом виде
    key = salted_hmac("identity.throttle", f"{kind}:{value}", algorithm="sha256").hexdigest()
    row, _ = LoginThrottle.objects.get_or_create(key=key, window_started_at=_window())
    rows = LoginThrottle.objects.filter(pk=row.pk)
    rows.update(count=F("count") + 1)
    count = rows.values_list("count", flat=True).get()
    # событие только на первый отказ в окне, иначе перебор раздует неизменяемую таблицу
    if count == limit + 1:
        ref = ObjectRef("login_throttle", row.uuid)
        audit.record(actor, "throttle.limited", ref, "исчерпан лимит попыток", {"kind": kind})
    return row.pk, count <= limit


def refund(pk):
    LoginThrottle.objects.filter(pk=pk, count__gt=0).update(count=F("count") - 1)


def _window():
    size = settings.THROTTLE_WINDOW
    return datetime.fromtimestamp(int(time.time()) // size * size, UTC)
