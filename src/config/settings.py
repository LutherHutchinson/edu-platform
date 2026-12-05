import os

SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "dev")
ALLOWED_HOSTS = ["localhost", "127.0.0.1"]
INSTALLED_APPS = []
ROOT_URLCONF = "config.urls"
USE_TZ = True
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "HOST": os.environ.get("POSTGRES_HOST", "127.0.0.1"),
        "PORT": os.environ.get("POSTGRES_PORT", "55418"),
        "NAME": os.environ.get("POSTGRES_DB", "edu"),
        "USER": os.environ.get("POSTGRES_USER", "edu"),
        "PASSWORD": os.environ.get("POSTGRES_PASSWORD", "dev"),
        "OPTIONS": {"connect_timeout": 3},
    }
}
