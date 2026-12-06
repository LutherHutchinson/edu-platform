from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from django.db import connection


def together(fn, n=2):
    """Запускает fn в n потоках одновременно, каждый на своём соединении."""
    barrier = Barrier(n, timeout=10)

    def run(_):
        try:
            barrier.wait()
            return fn()
        finally:
            connection.close()

    with ThreadPoolExecutor(n) as pool:
        return list(pool.map(run, range(n)))
