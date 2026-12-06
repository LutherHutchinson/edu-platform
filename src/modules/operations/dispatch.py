from django.db import transaction


def dispatch(operation):
    """Доставка в очередь только после фиксации: иначе воркер увидит операцию раньше, чем она записана."""
    # робастно: недоступный брокер не должен ронять вызывающего, операция уже записана и её подберёт sweeper
    transaction.on_commit(lambda: deliver(operation), robust=True)


def deliver(operation):
    # импорт внутри: tasks тянет worker, а тот commands, а commands использует dispatch
    from modules.operations.tasks import execute_operation

    execute_operation.delay(str(operation))
