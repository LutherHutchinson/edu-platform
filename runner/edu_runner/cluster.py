import hashlib
import hmac
import re
import threading
import time
from dataclasses import dataclass

import psycopg

NAME = re.compile(r"env_[0-9a-f]{16}")


def role_password(key, name):
    """Тот же расчёт, что у платформы: пароль роли среды нигде не хранится."""
    if not NAME.fullmatch(name):
        raise ValueError("environment name is invalid")
    return hmac.new(key, f"role:{name}".encode(), hashlib.sha256).hexdigest()


@dataclass(frozen=True)
class Control:
    """Управляющая учётная запись: отмена и завершение чужих backend, прав на данные нет."""

    host: str
    port: int
    user: str
    password: str

    def cancel(self, pid, name, deadline):
        """Отправлена ли отмена; ответ нужен лишь для учёта, исход виден по самому запросу."""
        if not _is_pid(pid):
            return False
        return _bounded(lambda: self._signal("pg_cancel_backend", pid, name), deadline) is not None

    def stop(self, pid, name, deadline):
        """True только если backend подтверждённо завершён; pid адресуется вместе с базой и ролью среды."""

        if not _is_pid(pid):
            return False

        def work():
            with self._connect() as conn:
                conn.execute(_QUERY.format("pg_terminate_backend(pid)"), [pid, name, name])
                end = time.monotonic() + deadline
                while time.monotonic() < end:
                    if not conn.execute(_QUERY.format("pid"), [pid, name, name]).fetchall():
                        return True
                    time.sleep(0.05)
                return False

        return bool(_bounded(work, deadline))

    def _signal(self, fn, pid, name):
        with self._connect() as conn:
            return conn.execute(_QUERY.format(f"{fn}(pid)"), [pid, name, name]).fetchall()

    def _connect(self):
        return psycopg.connect(
            dbname="postgres",
            user=self.user,
            password=self.password,
            host=self.host,
            port=self.port,
            connect_timeout=2,
            autocommit=True,
            **_LIVENESS,
            tcp_user_timeout=3000,
        )


# оборванный канал без FIN должен обнаруживаться ОС, иначе поток и слот зависнут навсегда
_LIVENESS = {"keepalives": 1, "keepalives_idle": 10, "keepalives_interval": 5, "keepalives_count": 3}


def _is_pid(pid):
    return isinstance(pid, int) and not isinstance(pid, bool) and pid > 0


_QUERY = "SELECT {} FROM pg_stat_activity WHERE pid = %s AND datname = %s AND usename = %s"


def _bounded(fn, seconds):
    """Дедлайн на стороне клиента: зависший сокет не должен держать runner."""
    out = []

    def work():
        try:
            out.append(fn())
        except psycopg.Error:
            pass

    worker = threading.Thread(target=work, daemon=True)
    worker.start()
    worker.join(seconds)
    return out[0] if out else None


@dataclass(frozen=True)
class Cluster:
    host: str
    port: int
    role_key: bytes
    control: Control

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
            **_LIVENESS,
            tcp_user_timeout=30000,
        )
