import os

# тестовая БД создаётся и мигрируется под владельцем, права edu_app проверяются отдельными подключениями
os.environ["DJANGO_DB_ROLE"] = "owner"

from config.settings import *  # noqa: E402, F403
