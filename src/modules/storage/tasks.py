from uuid import uuid4

from celery import shared_task

from modules.storage import commands
from modules.storage.contracts import SERVICE
from shared.actor import ActorContext, Role


@shared_task(name="storage.cleanup")
def cleanup_uploads():
    commands.cleanup_temporary(ActorContext(user_uuid=None, correlation_id=uuid4(), roles=(Role(SERVICE),)))
