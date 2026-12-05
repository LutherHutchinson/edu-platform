import os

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


SECRET_KEY = secret("DJANGO_SECRET_KEY")
ALLOWED_HOSTS = ["localhost", "127.0.0.1"]
INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "modules.audit",
    "modules.identity",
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
THROTTLE_WINDOW = int(os.environ.get("THROTTLE_WINDOW", "900"))
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
TEMPLATES = [{"BACKEND": "django.template.backends.django.DjangoTemplates", "APP_DIRS": True}]
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]
ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"
USE_TZ = True
LANGUAGE_CODE = "ru-ru"
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "HOST": os.environ.get("POSTGRES_HOST", "127.0.0.1"),
        "PORT": os.environ.get("POSTGRES_PORT", "55418"),
        "NAME": os.environ.get("POSTGRES_DB", "edu"),
        **db_credentials(os.environ.get("DJANGO_DB_ROLE", "app")),
        "OPTIONS": {"connect_timeout": 3},
    }
}
