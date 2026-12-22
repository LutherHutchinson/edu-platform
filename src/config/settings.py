import os
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured


def secret(name):
    value = os.environ.get(name)
    if not value:
        raise ImproperlyConfigured(f"environment variable {name} is not set")
    return value


def db_credentials(role):
    """Приложение работает под edu_app, владелец нужен только миграциям и тестам."""
    if role == "app":
        return {"USER": "edu_app", "PASSWORD": secret("POSTGRES_APP_PASSWORD")}
    if role == "owner":
        return {"USER": os.environ.get("POSTGRES_USER", "edu"), "PASSWORD": secret("POSTGRES_PASSWORD")}
    raise ImproperlyConfigured("environment variable DJANGO_DB_ROLE must be app or owner")


def db_pool(value):
    """Пул на процесс; сумма по всем процессам должна помещаться в max_connections базы."""
    if not value:
        value = "20"
    if not (value.isascii() and value.isdigit()):
        raise ImproperlyConfigured("environment variable POSTGRES_POOL_MAX must be a non-negative integer")
    size = int(value)
    return {"pool": {"min_size": 0, "max_size": size, "timeout": 5}} if size else {}


SECRET_KEY = secret("DJANGO_SECRET_KEY")
ALLOWED_HOSTS = ["localhost", "127.0.0.1"]
INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.staticfiles",
    "modules.audit",
    "modules.identity",
    "modules.academic_structure",
    "modules.courses",
    "modules.operations",
    "modules.environments",
    "modules.execution",
    "modules.assignments",
    "modules.assessment",
    "modules.knowledge",
    "modules.storage",
    "modules.content_management",
    "modules.projects",
]
AUTH_USER_MODEL = "identity.User"
PASSWORD_HASHERS = ["django.contrib.auth.hashers.Argon2PasswordHasher"]
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": f"django.contrib.auth.password_validation.{name}"}
    for name in (
        "UserAttributeSimilarityValidator",
        "MinimumLengthValidator",
        "CommonPasswordValidator",
        "NumericPasswordValidator",
    )
]
TOTP_ENCRYPTION_KEY = secret("TOTP_ENCRYPTION_KEY")
# OQ-W17: временные значения до реестра лимитов
LOGIN_FAILURE_LIMIT = int(os.environ.get("LOGIN_FAILURE_LIMIT", "10"))
# выше лимита на email: за NAT вуза с одного адреса входят многие
LOGIN_ADDR_LIMIT = int(os.environ.get("LOGIN_ADDR_LIMIT", "100"))
REGISTER_LIMIT = int(os.environ.get("REGISTER_LIMIT", "10"))
JOIN_FAILURE_LIMIT = int(os.environ.get("JOIN_FAILURE_LIMIT", "10"))
JOIN_ADDR_LIMIT = int(os.environ.get("JOIN_ADDR_LIMIT", "100"))
THROTTLE_WINDOW = int(os.environ.get("THROTTLE_WINDOW", "900"))
STAFF_IDLE_TIMEOUT = int(os.environ.get("STAFF_IDLE_TIMEOUT", "1800"))
STAFF_SESSION_LIMIT = int(os.environ.get("STAFF_SESSION_LIMIT", "43200"))
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
STATIC_URL = "/static/"
STATICFILES_DIRS = [Path(__file__).resolve().parents[1] / "static"]
# workflows не Django-приложение, поэтому его шаблоны подключены каталогом
TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [Path(__file__).resolve().parents[1] / name for name in ("templates", "workflows/templates")],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "config.theme.context",
                "config.menu.context",
                "config.home.context",
            ],
        },
    }
]
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "config.sessions.staff_session_limits",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]
ROOT_URLCONF = "config.urls"
# без своего обработчика Django при DEBUG=False шлёт ошибки запросов только на почту админам
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {"safe": {"()": "config.logs.SafeFormatter", "format": "%(levelname)s %(name)s: %(message)s"}},
    "handlers": {"console": {"class": "logging.StreamHandler", "formatter": "safe"}},
    "root": {"handlers": ["console"], "level": "WARNING"},
    "loggers": {
        "django": {"handlers": ["console"], "level": "WARNING", "propagate": False},
        # предупреждения пула содержат адрес и порт базы
        "psycopg.pool": {"level": "ERROR"},
    },
}
WSGI_APPLICATION = "config.wsgi.application"
# пояс вуза: в нём вводят и видят время, в базе остаётся UTC
TIME_ZONE = os.environ.get("PLATFORM_TIME_ZONE", "Europe/Moscow")
USE_TZ = True
LANGUAGE_CODE = "ru-ru"
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "HOST": os.environ.get("POSTGRES_HOST", "127.0.0.1"),
        "PORT": os.environ.get("POSTGRES_PORT", "55418"),
        "NAME": os.environ.get("POSTGRES_DB", "edu"),
        **db_credentials(os.environ.get("DJANGO_DB_ROLE", "app")),
        "OPTIONS": {"connect_timeout": 3, **db_pool(os.environ.get("POSTGRES_POOL_MAX"))},
        # пул проверяет соединение перед выдачей, иначе после перезапуска базы отдаёт мёртвое
        "CONN_HEALTH_CHECKS": True,
    }
}

# Redis только очередь доставки; состояние операций живёт в PostgreSQL
REDIS_URL = os.environ.get("REDIS_URL", "redis://127.0.0.1:56379/0")
CELERY_BROKER_URL = REDIS_URL
# задача подтверждается после выполнения: упавший воркер возвращает её в очередь, дубль гасит FSM операции
CELERY_TASK_ACKS_LATE = True
CELERY_TASK_REJECT_ON_WORKER_LOST = True
CELERY_TASK_IGNORE_RESULT = True
# иначе воркер заменяет обработчики на свои, и SafeFormatter в нём не действует
CELERY_WORKER_HIJACK_ROOT_LOGGER = False
# OQ-W17: временные значения до реестра лимитов, секунды
OPERATIONS_STALE_AFTER = int(os.environ.get("OPERATIONS_STALE_AFTER", "60"))
OPERATIONS_REDELIVER_AFTER = int(os.environ.get("OPERATIONS_REDELIVER_AFTER", "30"))
OPERATIONS_HEARTBEAT_EVERY = float(os.environ.get("OPERATIONS_HEARTBEAT_EVERY", "10"))
# событие, отправленное давно и не доставленное, уходит снова: сообщение могло пропасть вместе с Redis
OPERATIONS_EVENT_REDELIVER_AFTER = int(os.environ.get("OPERATIONS_EVENT_REDELIVER_AFTER", "120"))
# вид операции -> очередь; остальные идут в очередь по умолчанию. Проверка ждёт готовности копии,
# а провижининг копии идёт в очереди по умолчанию: общий пул дал бы тупик
OPERATIONS_QUEUES = {"assessment.check": "assessment"}
# expires больше периода: иначе при заторе в очереди дольше периода relay и sweep не выполнялись бы вовсе
CELERY_BEAT_SCHEDULE = {
    "operations-sweep": {"task": "operations.sweep", "schedule": 15.0, "options": {"expires": 60}},
    "operations-relay": {"task": "operations.relay", "schedule": 5.0, "options": {"expires": 60}},
    "environments-recover": {"task": "environments.recover", "schedule": 60.0, "options": {"expires": 60}},
    "environments-cleanup": {"task": "environments.cleanup", "schedule": 600.0, "options": {"expires": 600}},
    "environments-archive": {"task": "environments.archive_idle", "schedule": 3600.0, "options": {"expires": 600}},
    "storage-cleanup": {"task": "storage.cleanup", "schedule": 3600.0, "options": {"expires": 600}},
}

# файлы storage на диске сервера (WORK-CR-014), каталог входит в резервные копии
# база практики без активности дольше этого срока удаляется
ENVIRONMENT_IDLE_DAYS = int(os.environ.get("ENVIRONMENT_IDLE_DAYS", "14"))

FILES_ROOT = os.environ.get("FILES_ROOT") or str(Path(__file__).resolve().parents[2] / "var" / "files")
FILES_MAX = int(os.environ.get("FILES_MAX_MB", "20")) * 1024 * 1024
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    "files": {"BACKEND": "django.core.files.storage.FileSystemStorage", "OPTIONS": {"location": FILES_ROOT}},
}

# учебный кластер отдельный сервер; провижининг под учётной записью без прав суперпользователя
LEARNING_DB = {
    "HOST": os.environ.get("LEARNING_DB_HOST", "127.0.0.1"),
    "PORT": os.environ.get("LEARNING_DB_PORT", "55420"),
    "USER": "provisioner",
    "PASSWORD": secret("LEARNING_PROVISIONER_PASSWORD"),
}
# кластер проверок это физическая копия учебного, поэтому учётная запись та же
CHECK_DB = {
    **LEARNING_DB,
    "HOST": os.environ.get("CHECK_DB_HOST", "127.0.0.1"),
    "PORT": os.environ.get("CHECK_DB_PORT", "55421"),
}
# пароли ролей сред считаются из этого ключа и нигде не хранятся
LEARNING_ROLE_KEY = secret("LEARNING_ROLE_KEY")

# отправка с состоянием БД выключена, пока владелец не отметил G1-06 как verified
SUBMIT_WITH_DB_ENABLED = os.environ.get("SUBMIT_WITH_DB_ENABLED") == "1"
# автоматическая оценка выключена, пока критерий G1-07 не verified
ASSESSMENT_ENABLED = os.environ.get("ASSESSMENT_ENABLED") == "1"

# значения из эксперимента WORK-POC-06 и не продуктовые (OQ-W17): drain и весь freeze в секундах
SNAPSHOTS = {
    "drain_s": float(os.environ.get("SNAPSHOT_DRAIN_S", "6")),
    "freeze_s": float(os.environ.get("SNAPSHOT_FREEZE_S", "15")),
    "copy_s": float(os.environ.get("SNAPSHOT_COPY_S", "60")),
    "max_size": int(os.environ.get("SNAPSHOT_MAX_SIZE", str(100 * 1024 * 1024))),
    "max_objects": int(os.environ.get("SNAPSHOT_MAX_OBJECTS", "2000")),
    "transfer_s": float(os.environ.get("SNAPSHOT_TRANSFER_S", "60")),
    "queue_s": float(os.environ.get("SNAPSHOT_QUEUE_S", "60")),
    "slots": int(os.environ.get("SNAPSHOT_SLOTS", "2")),
    "checksum_s": float(os.environ.get("SNAPSHOT_CHECKSUM_S", "20")),
    "abandon_s": float(os.environ.get("SNAPSHOT_ABANDON_S", "600")),
    "hold_s": float(os.environ.get("SNAPSHOT_HOLD_S", "900")),
}

# база сверх квоты не принимает запросы до сброса; меньше предела снимка, чтобы её можно было отправить
LEARNING_DB_QUOTA = int(os.environ.get("LEARNING_DB_QUOTA_MB", "50")) * 1024 * 1024
RUNNER_URL = os.environ.get("RUNNER_URL", "http://127.0.0.1:55430")
RUNNER_CAPABILITY_KEY = secret("RUNNER_CAPABILITY_KEY")
# второй runner смотрит только в кластер проверок, ключ свой: токен студенческого к нему не подходит
CHECK_RUNNER_URL = os.environ.get("CHECK_RUNNER_URL", "http://127.0.0.1:55431")
CHECK_RUNNER_CAPABILITY_KEY = secret("CHECK_RUNNER_CAPABILITY_KEY")
# runner SQLite без кластера и с собственным ключом
SQLITE_RUNNER_URL = os.environ.get("SQLITE_RUNNER_URL", "http://127.0.0.1:55432")
SQLITE_RUNNER_CAPABILITY_KEY = secret("SQLITE_RUNNER_CAPABILITY_KEY")
# значения консервативные и не продуктовые, итоговые числа определяет OQ-W17
EXECUTION = {
    "wait_ms": int(os.environ.get("EXECUTION_WAIT_MS", "2000")),
    "timeout_ms": int(os.environ.get("EXECUTION_TIMEOUT_MS", "5000")),
    "max_rows": int(os.environ.get("EXECUTION_MAX_ROWS", "1000")),
    "max_bytes": int(os.environ.get("EXECUTION_MAX_BYTES", "1000000")),
    "capability_ttl": 30,
    # зеркало RUNNER_SESSION_TTL: истечение решает runner, здесь только показываемый срок
    "session_ttl": int(os.environ.get("EXECUTION_SESSION_TTL", "50")),
}
