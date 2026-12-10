"""Два пула Celery, как в рабочей системе: по умолчанию и проверок."""

import multiprocessing
from contextlib import contextmanager

from celery.contrib.testing.worker import start_worker
from django.db import connections
from kombu.asynchronous import set_event_loop

from config.celery import app


def _serve(stop, slots, db_blocker, queues):
    """Воркер в своём процессе: два воркера в одном делят цикл kombu и падают, а queues меняет состояние app."""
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
    opts = {"perform_ping_check": False, "loglevel": "WARNING", "pool": "threads", "concurrency": slots}
    if queues:
        opts["queues"] = queues
    with start_worker(app, **opts):
        stop.wait()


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
