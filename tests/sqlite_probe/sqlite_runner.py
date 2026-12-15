"""Родитель пробы: процесс на запрос, срок и разбор причин смерти процесса."""

import json
import os
import select
import signal
import subprocess
import sys
import threading
import time

WORKER = os.path.join(os.path.dirname(__file__), "sqlite_worker.py")
MB = 1024 * 1024
LIMITS = {
    "timeout_ms": 1000,
    "max_rows": 1000,
    "max_bytes": 100_000,
    "max_pages": 256,
    "max_sql": 100_000,
    "heap_bytes": 64 * MB,
    "max_length": MB,
    "mem_bytes": 256 * MB,
    "cpu_s": 5,
    "fsize": 4 * MB,
}
GRACE_S = 2
READY_S = 10
PAGE = 4096
# (граница среза 1, лимиты движка, лимиты ОС)
MODES = {
    "baseline": (False, False, False),
    "hardened": (True, True, True),
    "engine only": (True, True, False),
    "os only": (True, False, True),
}
STARTED = []


class Run:
    def __init__(self, db, statements, mode="hardened", limits=None, watchdog=None):
        boundary, engine, ops = MODES[mode]
        self.limits = limits or LIMITS
        req = {
            "db": db,
            "statements": statements,
            "boundary": boundary,
            "engine": engine,
            "os": ops,
            "limits": self.limits,
        }
        self.created = self.started = time.monotonic()
        self.proc = subprocess.Popen(
            [sys.executable, WORKER], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE
        )
        STARTED.append(self.proc)
        # запрос длиннее буфера пайпа блокирует запись, пока воркер не читает, поэтому пишем из потока
        self.sender = threading.Thread(target=self._send, args=(json.dumps(req).encode(),), daemon=True)
        self.sender.start()
        # ждём готовности воркера с лимитом: зависший старт не должен вешать родителя
        waiting = select.select([self.proc.stderr], [], [], READY_S)[0]
        self.ready = bool(waiting) and self.proc.stderr.readline() == b"ready\n"
        # срок запроса считается от готовности: медленный старт процесса не съедает время студента
        self.started = time.monotonic()
        # срок родителя: срок запроса и запас на запуск, у запуска без лимитов его задаёт вызывающий
        self.deadline = watchdog or self.limits["timeout_ms"] / 1000 + GRACE_S
        self.out = b""
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    def _send(self, payload):
        try:
            self.proc.stdin.write(payload)
            self.proc.stdin.close()
        except OSError:
            # воркер умер или убит, не дочитав запрос; причину даст result()
            pass

    def _read(self):
        self.out = self.proc.stdout.read()

    @property
    def pid(self):
        return self.proc.pid

    def cancel(self):
        if self.ready:
            self.proc.send_signal(signal.SIGUSR1)

    def result(self):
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
            return self._finish("limit" if code == -signal.SIGXCPU else "infra_error", reason)
        found = json.loads(self.out)
        found["elapsed"] = time.monotonic() - self.started
        return found

    def _finish(self, status, reason):
        self.proc.kill()
        self.proc.wait()
        self.sender.join()
        if self.reader.is_alive():
            self.reader.join()
        return {"status": status, "reason": reason, "elapsed": time.monotonic() - self.created}


def run(db, statements, mode="hardened", limits=None, watchdog=None):
    return Run(db, statements, mode, limits, watchdog).result()
