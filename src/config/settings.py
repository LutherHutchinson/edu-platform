import os

from django.core.exceptions import ImproperlyConfigured


def secret(name):
    value = os.environ.get(name)
    if not value:
        raise ImproperlyConfigured(f"environment variable {name} is not set")
    return value


SECRET_KEY = secret("DJANGO_SECRET_KEY")
ALLOWED_HOSTS = ["localhost", "127.0.0.1"]
# auth, contenttypes и sessions нельзя включать до своей модели пользователя: их миграции привяжутся к стандартной
INSTALLED_APPS = []
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]
ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"
USE_TZ = True
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "HOST": os.environ.get("POSTGRES_HOST", "127.0.0.1"),
        "PORT": os.environ.get("POSTGRES_PORT", "55418"),
        "NAME": os.environ.get("POSTGRES_DB", "edu"),
        "USER": os.environ.get("POSTGRES_USER", "edu"),
        "PASSWORD": secret("POSTGRES_PASSWORD"),
        "OPTIONS": {"connect_timeout": 3},
    }
}
