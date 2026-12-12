"""Два пула Celery, как в рабочей системе: по умолчанию и проверок."""

import multiprocessing
import os
import signal
from contextlib import contextmanager
from time import monotonic, sleep

import billiard
from celery.contrib.testing.worker import start_worker
from django.db import connection, connections
from kombu.asynchronous import set_event_loop

from config.celery import app
from modules.operations.models import Operation


def _serve(stop, slots, db_blocker, queues):
    """Воркер в своём процессе: два воркера в одном делят цикл kombu и падают, а queues меняет состояние app."""
    _reset_inherited(db_blocker)
    opts = {"perform_ping_check": False, "loglevel": "WARNING", "pool": "threads", "concurrency": slots}
    if queues:
        opts["queues"] = queues
    with start_worker(app, **opts):
        stop.wait()


def _reset_inherited(db_blocker):
    # соединения родителя унаследованы по fork; закрывать их нельзя, иначе оборвём родителю
    for conn in connections.all():
        conn.connection = None
        # пул тоже унаследован без своих служебных потоков; psycopg не рвёт чужие соединения при сборке
        getattr(type(conn), "_connection_pools", {}).clear()
    # пулы брокера тоже унаследованы: сбрасываем, не закрывая, ленивые создадутся заново
    app._pool = None
    app.amqp._producer_pool = None
    set_event_loop(None)
    # блокировка БД pytest-django скопирована по fork, а у родителя её снимает фикстура committed
    db_blocker.unblock()


def _serve_prefork(db_blocker):
    _reset_inherited(db_blocker)
    # на macOS billiard по умолчанию spawn, в проде на Linux fork
    billiard.set_start_method("fork", force=True)
    app.worker_main(["worker", "--pool=prefork", "--concurrency=1", "-l", "WARNING"])


@contextmanager
def workers(slots, db_blocker):
    """Пул по умолчанию (провижининг) и пул проверок с равным числом слотов; db_blocker из pytest-django."""
    ctx = multiprocessing.get_context("fork")
    stop = ctx.Event()
    pools = [ctx.Process(target=_serve, args=(stop, slots, db_blocker, q)) for q in (None, ["assessment"])]
    for pool in pools:
        pool.start()
    try:
        yield
    finally:
        stop.set()
        for pool in pools:
            pool.join(timeout=15)
            if pool.is_alive():
                pool.terminate()


@contextmanager
def worker_process(db_blocker):
    """Один воркер очереди по умолчанию в своём процессе, чтобы его можно было убить."""
    ctx = multiprocessing.get_context("fork")
    stop = ctx.Event()
    process = ctx.Process(target=_serve, args=(stop, 1, db_blocker, None))
    process.start()
    try:
        yield process
    finally:
        # set() при убитом ожидающем зависает навсегда
        if process.is_alive():
            stop.set()
            process.join(timeout=15)
            process.kill()


@contextmanager
def prefork_worker(db_blocker):
    """Воркер с пулом prefork, как в проде: потомок может погибнуть, главный процесс живёт."""
    process = multiprocessing.get_context("fork").Process(target=_serve_prefork, args=(db_blocker,))
    process.start()
    try:
        yield process
    finally:
        process.terminate()
        process.join(timeout=20)
        if process.is_alive():
            process.kill()


def stop_here(reached):
    """Подмена вызова: сообщает, что воркер дошёл до этого места, и держит его там до SIGKILL."""

    def hang(*args, **kwargs):
        reached.set()
        sleep(600)

    return hang


def kill(process):
    os.kill(process.pid, signal.SIGKILL)
    process.join(timeout=15)
    assert process.exitcode == -signal.SIGKILL
    # PostgreSQL снимает блокировки погибшего не мгновенно
    query = "SELECT count(*) FROM pg_locks l JOIN pg_database d ON d.oid = l.database WHERE locktype = 'advisory'"

    def released():
        with connection.cursor() as cur:
            cur.execute(query + " AND datname = current_database()")
            return not cur.fetchone()[0]

    wait_until(released, timeout=15)


def wait_until(ready, timeout):
    end = monotonic() + timeout
    while not ready():
        assert monotonic() < end, "timed out"
        sleep(0.1)


def wait_for(operation, status, timeout):
    wait_until(lambda: Operation.objects.get(uuid=operation).status == status, timeout)
