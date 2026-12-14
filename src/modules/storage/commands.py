import hashlib
from datetime import timedelta

from django.core.files.base import ContentFile
from django.core.files.storage import storages
from django.db import transaction
from django.utils import timezone

from modules.storage import files
from modules.storage.contracts import SERVICE
from modules.storage.exceptions import Forbidden, NotFound, ValidationError
from modules.storage.models import FileVersion, UploadSession

UPLOAD_TTL = timedelta(hours=1)


def start_upload(actor, name, size):
    _require_author(actor)
    files.check_upload(name, size)
    expires = timezone.now() + UPLOAD_TTL
    return UploadSession.objects.create(owner_id=actor.user_uuid, name=name, size=size, expires_at=expires).to_ref()


def complete_upload(actor, upload, content):
    """Отклонённое содержимое на диск не пишется; повтор возвращает ту же версию."""
    _require_author(actor)
    with transaction.atomic():
        mine = UploadSession.objects.select_for_update().filter(uuid=files.as_uuid(upload), owner_id=actor.user_uuid)
        session = mine.first()
        if session is None:
            raise NotFound("upload is not available")
        if session.version_id:
            return session.version.to_ref()
        if session.expires_at <= timezone.now():
            raise ValidationError("загрузка устарела, выберите файл ещё раз")
        kind = files.content_type(session.name, session.size, content)
        session.version = _keep(session, kind, content)
        session.save(update_fields=["version"])
    return session.version.to_ref()


def cleanup_temporary(actor):
    """Убирает просроченные незавершённые загрузки; версии файлов не трогает."""
    if actor.user_uuid is not None or not actor.has_role(SERVICE):
        raise Forbidden("cleanup belongs to the scheduler")
    with transaction.atomic():
        stale = UploadSession.objects.select_for_update(skip_locked=True).filter(
            version=None, expires_at__lt=timezone.now()
        )
        for session in stale:
            storages["files"].delete(session.uuid.hex)
            session.delete()


def _keep(session, kind, content):
    store, key = storages["files"], session.uuid.hex
    # остаток прежней попытки, у которой не дошла транзакция
    store.delete(key)
    store.save(key, ContentFile(content))
    return FileVersion.objects.create(
        owner_id=session.owner_id,
        name=session.name,
        content_type=kind,
        size=session.size,
        sha256=hashlib.sha256(content).hexdigest(),
        key=key,
    )


def _require_author(actor):
    # файлы студентов появятся вместе с антивирусом (решение 4 WORK-M1A-029)
    if actor.user_uuid is None or not (actor.mfa_passed and actor.has_role("content")):
        raise Forbidden("content role with MFA is required")
