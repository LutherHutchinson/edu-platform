import csv
import statistics
import threading
import time
from pathlib import Path

import cluster
import psycopg

WARMUP = 10
SERIES = 3
SIZE = 100
OUT = Path(__file__).resolve().parents[2] / "docs/06-quality/poc/evidence/WORK-POC-01"


def timed(fn):
    started = time.perf_counter()
    result = fn()
    return (time.perf_counter() - started) * 1000, result


def create(pg, env, monitor):
    spent, created = timed(pg.create_env)
    pg.drop_env(created)
    return spent


def connect(pg, env, monitor):
    spent, conn = timed(lambda: cluster.connect(env.db, env.role, env.password))
    conn.close()
    return spent


def cancel(pg, env, monitor):
    return _interrupt(env, monitor, lambda conn: conn.cancel_safe(), psycopg.errors.QueryCanceled)


def terminate(pg, env, monitor):
    def kill(conn):
        cluster.terminate_backend(conn.info.backend_pid)

    return _interrupt(env, monitor, kill, psycopg.errors.AdminShutdown)


def _interrupt(env, monitor, action, expected):
    """Время от начала отмены до получения ошибки клиентом запроса."""
    outcome = []

    def sleep(conn):
        try:
            conn.execute("SELECT pg_sleep(30)")
        except psycopg.Error as err:
            outcome.append((time.perf_counter(), err))

    with cluster.connect(env.db, env.role, env.password) as conn:
        thread = threading.Thread(target=sleep, args=(conn,))
        thread.start()
        _wait_sleeping(monitor, conn.info.backend_pid)
        started = time.perf_counter()
        action(conn)
        thread.join(timeout=40)
    finished, err = outcome[0]
    if not isinstance(err, expected):
        raise err
    return (finished - started) * 1000


def _wait_sleeping(monitor, pid):
    query = "SELECT 1 FROM pg_stat_activity WHERE pid = %s AND wait_event = 'PgSleep'"
    deadline = time.monotonic() + 5
    while not monitor.execute(query, [pid]).fetchone():
        if time.monotonic() > deadline:
            raise TimeoutError(f"backend {pid} is not sleeping")
        time.sleep(0.01)


def percentiles(values):
    q = statistics.quantiles(values, n=100, method="inclusive")
    return q[49], q[94], q[98]


def main():
    pg = cluster.Cluster()
    pg.bootstrap()
    env = pg.create_env()
    rows = []
    with cluster.admin() as monitor:
        size = monitor.execute("SELECT pg_database_size(%s)", [cluster.TEMPLATE_DB]).fetchone()[0]
        print(f"template size: {size} bytes")
        print(f"warmup {WARMUP}, series {SERIES} x {SIZE}, ms")
        print(f"{'operation':<10} {'series':<6} {'p50':>8} {'p95':>8} {'p99':>8} {'max':>8}")
        for op in (create, connect, cancel, terminate):
            for _ in range(WARMUP):
                op(pg, env, monitor)
            total = []
            for series in range(1, SERIES + 1):
                values = [op(pg, env, monitor) for _ in range(SIZE)]
                rows += [(op.__name__, series, i, f"{v:.3f}") for i, v in enumerate(values, 1)]
                total += values
                report(op.__name__, series, values)
            report(op.__name__, "all", total)
    OUT.mkdir(parents=True, exist_ok=True)
    with (OUT / "measurements.csv").open("w", newline="") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(["operation", "series", "n", "ms"])
        writer.writerows(rows)


def report(name, series, values):
    stats = " ".join(f"{v:>8.1f}" for v in (*percentiles(values), max(values)))
    print(f"{name:<10} {series!s:<6} {stats}", flush=True)


if __name__ == "__main__":
    main()
