import os

import django
from celery import Celery
from celery.signals import worker_init

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

app = Celery("edu")
app.config_from_object("django.conf:settings", namespace="CELERY")
app.autodiscover_tasks()


@worker_init.connect
def register_workflows(**_):
    """Процессы без Django-приложения подключаются в воркере: операции и подписки живут в памяти процесса."""
    django.setup()
    from workflows import assessment

    assessment.register()
