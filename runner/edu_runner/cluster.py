import hashlib
import hmac
import re
from dataclasses import dataclass

import psycopg

NAME = re.compile(r"env_[0-9a-f]{16}")


def role_password(key, name):
    """Тот же расчёт, что у платформы: пароль роли среды нигде не хранится."""
    if not NAME.fullmatch(name):
        raise ValueError("environment name is invalid")
    return hmac.new(key, f"role:{name}".encode(), hashlib.sha256).hexdigest()


@dataclass(frozen=True)
class Cluster:
    host: str
    port: int
    role_key: bytes

    def connect(self, name):
        """Подключение под ролью самой среды: прав вне своей базы у runner на этом пути нет."""
        return psycopg.connect(
            dbname=name,
            user=name,
            password=role_password(self.role_key, name),
            host=self.host,
            port=self.port,
            connect_timeout=5,
            autocommit=True,
        )
