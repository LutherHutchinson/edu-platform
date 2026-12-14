from celery import shared_task

from workflows import archiving


@shared_task(name="environments.archive_idle")
def archive_environments():
    archiving.archive_idle()
