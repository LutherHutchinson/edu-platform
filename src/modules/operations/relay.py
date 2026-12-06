import logging

from django.db import transaction
from django.utils import timezone

from modules.operations.models import OutboxMessage

log = logging.getLogger(__name__)


def relay_outbox(send, limit=100):
    """Отправляет неопубликованные сообщения; сбой между отправкой и отметкой даёт повтор, не потерю."""
    sent = 0
    with transaction.atomic():
        rows = (
            OutboxMessage.objects.filter(published_at__isnull=True).order_by("id").select_for_update(skip_locked=True)
        )
        for row in rows[:limit]:
            try:
                send(row)
            except Exception as err:
                # текст ошибки не пишем: в нём бывает содержимое события
                log.error(
                    "outbox send failed: event_id=%s type=%s error=%s", row.event_id, row.type, type(err).__name__
                )
                break
            row.published_at = timezone.now()
            row.save(update_fields=["published_at"])
            sent += 1
    return sent
