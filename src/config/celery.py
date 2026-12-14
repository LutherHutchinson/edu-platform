import logging
import os

import django
from celery import Celery
from celery.signals import worker_init, worker_process_init
from django.apps import apps

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

app = Celery("edu")
app.config_from_object("django.conf:settings", namespace="CELERY")
app.autodiscover_tasks()


# потомки пула при spawn не наследуют реестр, им нужна своя регистрация
@worker_process_init.connect
@worker_init.connect
def register_workflows(**_):
    """Процессы без Django-приложения подключаются в воркере: операции и подписки живут в памяти процесса."""
    try:
        # повторный setup в потомке пула при spawn вешает его: задачи принимаются и не выполняются
        if not apps.ready:
            django.setup()
        from workflows import assessment, tasks  # noqa: F401

        assessment.register()
    except Exception:
        # Celery глотает исключения сигналов, а воркер без подписчиков молча считает события доставленными
        logging.getLogger(__name__).critical("workflow registration failed", exc_info=True)
        raise SystemExit(1) from None
