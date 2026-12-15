"""Родитель SQLite-адаптера: процесс на запрос, срок от готовности, разбор причин смерти процесса."""

import json
import os
import select
import signal
import subprocess
import sys
import threading
import time
from collections import deque

WORKER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "worker.py")
GRACE_S = 2
READY_S = 10
LIMIT_KEYS = ("timeout_ms", "max_rows", "max_bytes", "max_db_bytes", "max_sql", "max_length", "heap_bytes")
LIMIT_KEYS += ("mem_bytes", "cpu_s")
# хвост запущенных процессов нужен тестам и диагностике, не истории
STARTED = deque(maxlen=256)


def database_path(root, path):
    """Настоящий путь базы и причина отказа: (путь, None) или (None, причина)."""
    base = os.path.realpath(root)
    real = os.path.realpath(path)
    if not (real.startswith(base + os.sep) and os.path.isfile(real)):
        return None, "bad_database_path"
    # жёсткая ссылка на файл вне корня проходит realpath, но у неё больше одного имени
    if os.stat(real).st_nlink != 1:
        return None, "multiple_links"
    return real, None


class Job:
    def __init__(self, root, db, script, limits, profile="student", watchdog=None):
        for key in LIMIT_KEYS:
            if not isinstance(limits.get(key), int) or limits[key] <= 0:
                raise ValueError(f"limit {key} must be a positive integer")
        self.created = self.started = time.monotonic()
        self.early = None
        self.first_line = b""
        self.ready = False
        self.out = b""
        real, refusal = database_path(root, db)
        if real is None:
            self.early = {"status": "infra_error", "reason": refusal}
            self.proc = None
            return
        req = {"db": real, "script": script, "limits": limits, "profile": profile}
        self.deadline = limits["timeout_ms"] / 1000 + GRACE_S if watchdog is None else watchdog
        self.proc = subprocess.Popen(
            [sys.executable, "-I", WORKER],
            cwd=os.path.dirname(real),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        STARTED.append(self.proc)
        # запрос длиннее буфера пайпа блокирует запись, пока воркер не читает, поэтому пишем из потока
        self.sender = threading.Thread(target=self._send, args=(json.dumps(req).encode(),), daemon=True)
        self.sender.start()
        waiting = select.select([self.proc.stderr], [], [], READY_S)[0]
        line = self.proc.stderr.readline() if waiting else b""
        self.ready = line == b"ready\n"
        # то, что воркер успел написать вместо ready, нужно для диагностики
        self.first_line = b"" if self.ready else line
        # срок запроса считается от готовности: медленный старт процесса не съедает время студента
        self.started = time.monotonic()
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    @property
    def pid(self):
        return self.proc.pid if self.proc else None

    def _send(self, payload):
        try:
            self.proc.stdin.write(payload)
            self.proc.stdin.close()
        except OSError:
            # воркер умер или убит, не дочитав запрос; причину даст result()
            pass

    def _read(self):
        self.out = self.proc.stdout.read()

    def cancel(self):
        if self.ready:
            self.proc.send_signal(signal.SIGUSR1)

    def result(self):
        if self.early:
            return {**self.early, "elapsed": 0.0}
        if not self.ready:
            return self._finish("infra_error", "worker_not_ready")
        self.reader.join(max(0.1, self.deadline - (time.monotonic() - self.started)))
        if self.reader.is_alive():
            return self._finish("infra_error", "killed_after_deadline")
        self.proc.wait()
        code = self.proc.returncode
        if code != 0 or not self.out:
            reason = f"signal_{signal.Signals(-code).name}" if code and code < 0 else f"exit_{code}"
            # лимит CPU это вина запроса студента, остальные смерти процесса технический сбой
            status = "limit" if code == -signal.SIGXCPU else "infra_error"
            return self._finish(status, reason)
        try:
            found = json.loads(self.out)
        except ValueError:
            return self._finish("infra_error", "bad_reply")
        found["elapsed"] = time.monotonic() - self.started
        self._close()
        return found

    def _finish(self, status, reason):
        self.proc.kill()
        self.proc.wait()
        self.sender.join()
        if self.ready:
            self.reader.join()
        # после wait() процесса нет, pipe закрыт с его стороны, чтение не заблокируется
        tail = self.first_line + self.proc.stderr.read()
        self._close()
        found = {"status": status, "reason": reason, "elapsed": time.monotonic() - self.created}
        if tail:
            found["stderr"] = tail.decode(errors="replace")[-500:]
        return found

    def _close(self):
        for pipe in (self.proc.stdout, self.proc.stderr):
            pipe.close()


def run_query(root, db, script, limits, profile="student", watchdog=None):
    return Job(root, db, script, limits, profile, watchdog).result()
