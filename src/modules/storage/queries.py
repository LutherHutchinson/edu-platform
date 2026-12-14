from django.core import signing

from modules.storage import files
from modules.storage.exceptions import Forbidden, NotFound
from modules.storage.models import FileVersion

LINK_TTL = 300
_SALT = "storage.download"


def attachable(actor, versions):
    """Свои версии, пригодные к прикреплению: файл на диске сверен с суммой."""
    rows = _rows(versions, owner_id=actor.user_uuid)
    for row in rows:
        files.read(row)
    return tuple(row.to_ref() for row in rows)


def get_versions(actor, versions):
    """Без проверки прав: доступ к списку решает модуль, которому принадлежат вложения."""
    return tuple(row.to_ref() for row in _rows(versions))


def download_link(actor, version):
    """Права на объект проверяет вызывающий; токен годится только тому же пользователю."""
    if actor.user_uuid is None:
        raise Forbidden("sign in first")
    (row,) = _rows([version])
    return signing.dumps({"v": str(row.uuid), "u": str(actor.user_uuid)}, salt=_SALT)


def open_download(actor, token):
    try:
        data = signing.loads(token, salt=_SALT, max_age=LINK_TTL)
    except signing.BadSignature:
        raise NotFound("link is not valid") from None
    if data["u"] != str(actor.user_uuid):
        raise NotFound("link is not valid")
    (row,) = _rows([data["v"]])
    return row.to_ref(), files.read(row)


def _rows(versions, **mine):
    """Строки в порядке запроса; хоть одна чужая или неизвестная, значит отказ целиком."""
    wanted = [files.as_uuid(value) for value in versions]
    found = {row.uuid: row for row in FileVersion.objects.filter(uuid__in=wanted, **mine)}
    if len(found) != len(set(wanted)):
        raise NotFound("file is not available")
    return [found[value] for value in wanted]
