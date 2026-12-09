from django.conf import settings
from django.db import transaction

from modules.operations.models import Operation


def dispatch(operation):
    """Доставка в очередь только после фиксации: иначе воркер увидит операцию раньше, чем она записана."""
    # робастно: недоступный брокер не должен ронять вызывающего, операция уже записана и её подберёт sweeper
    transaction.on_commit(lambda: deliver(operation), robust=True)


def deliver(operation):
    # импорт внутри: tasks тянет worker, а тот commands, а commands использует dispatch
    from modules.operations.tasks import execute_operation

    execute_operation.apply_async(args=[str(operation)], queue=queue_of(operation))


def queue_of(operation):
    """Виды, которые ждут внешнее событие, идут в свой пул: иначе ожидающие обработчики вытесняют тех, кого ждут."""
    kind = Operation.objects.values_list("kind", flat=True).get(uuid=operation)
    return settings.OPERATIONS_QUEUES.get(kind)
