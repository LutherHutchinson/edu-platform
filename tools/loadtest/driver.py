import threading
import time

from loadtest.stats import Sample, summarize


def run_users(task, users, iterations, cleanup=None):
    """Каждый пользователь в своём потоке; ошибка задачи это отсчёт своего вида, а не остановка прогона."""
    if users < 1 or iterations < 1:
        raise ValueError("users and iterations must be positive")
    start = threading.Barrier(users)
    out = [[] for _ in range(users)]
    threads = [threading.Thread(target=_user, args=(task, n, iterations, start, out[n], cleanup)) for n in range(users)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return [s for part in out for s in part]


def measure(task, users, iterations, warmup=1, repeats=3, cleanup=None):
    for _ in range(warmup):
        run_users(task, users, iterations, cleanup)
    return [summarize(run_users(task, users, iterations, cleanup)) for _ in range(repeats)]


def _user(task, user, iterations, start, out, cleanup):
    try:
        start.wait()
        for i in range(iterations):
            began = time.perf_counter()
            try:
                kind = task(user, i)
            except Exception as err:
                kind = type(err).__name__
            out.append(Sample((time.perf_counter() - began) * 1000, kind))
    finally:
        if cleanup:
            cleanup()
