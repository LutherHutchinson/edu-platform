from celery import shared_task

from modules.environments import maintenance


@shared_task(name="environments.recover")
def recover_environments():
    maintenance.recover()


@shared_task(name="environments.cleanup")
def cleanup_snapshots():
    maintenance.cleanup()
