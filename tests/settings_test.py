import os

# тестовая БД создаётся и мигрируется под владельцем, права edu_app проверяются отдельными подключениями
os.environ["DJANGO_DB_ROLE"] = "owner"

from config.settings import *  # noqa: E402, F403

# одно окно на весь прогон, чтобы тесты лимитов не зависели от часов
THROTTLE_WINDOW = 10**9

# отдельная база Redis: сообщения тестов не попадают в рабочую очередь
CELERY_BROKER_URL = REDIS_URL.rsplit("/", 1)[0] + "/1"  # noqa: F405
