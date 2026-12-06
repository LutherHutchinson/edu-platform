import hashlib
from uuid import uuid4

from people import actor, make_user

from modules.environments.models import EnvironmentTemplate

SCRIPT = "CREATE TABLE field (id int PRIMARY KEY, name text);"


def make_template(script=SCRIPT, version="18"):
    return EnvironmentTemplate.objects.create(
        engine="postgresql",
        engine_version=version,
        init_script=script,
        checksum=hashlib.sha256(script.encode()).hexdigest(),
    )


def student():
    """Пользователь и контекст его запросов."""
    user = make_user()
    return user, actor(user=user.uuid)


def offering():
    return uuid4()
