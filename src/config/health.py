import logging

from django.db import Error, connection
from django.http import JsonResponse
from django.views.decorators.http import require_safe

log = logging.getLogger(__name__)


@require_safe
def ready(request):
    try:
        with connection.cursor() as cur:
            cur.execute("SELECT 1")
    except Error as err:
        # текст ошибки драйвера содержит адрес и пользователя, поэтому только класс
        log.error("readiness: database unavailable (%s)", type(err).__name__)
        return JsonResponse({"status": "unavailable"}, status=503)
    return JsonResponse({"status": "ok"})
