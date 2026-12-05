import csv
import statistics
import sys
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
    return {"create": spent}


def connect(pg, env, monitor):
    spent, conn = timed(lambda: cluster.connect(env.db, env.role, env.password))
    conn.close()
    return {"connect": spent}


def cancel(pg, env, monitor):
    _, client = _interrupt(env, monitor, lambda conn: conn.cancel_safe(), psycopg.errors.QueryCanceled)
    return {"cancel": client}


def terminate(pg, env, monitor):
    confirmed = []

    def kill(conn):
        if not cluster.terminate_backend(conn.info.backend_pid, conn.info.dbname):
            raise RuntimeError("termination not confirmed")
        confirmed.append(time.perf_counter())

    started, client = _interrupt(env, monitor, kill, psycopg.errors.AdminShutdown)
    return {"term_client": client, "term_confirm": (confirmed[0] - started) * 1000}


def _interrupt(env, monitor, action, expected):
    """Начало отмены и время до получения ошибки клиентом запроса, мс."""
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
    return started, (finished - started) * 1000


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


def main(out_file):
    pg = cluster.Cluster()
    pg.bootstrap()
    env = pg.create_env()
    rows = []
    with cluster.admin() as monitor:
        size = monitor.execute("SELECT pg_database_size(%s)", [cluster.TEMPLATE_DB]).fetchone()[0]
        print(f"template size: {size} bytes")
        print(f"warmup {WARMUP}, series {SERIES} x {SIZE}, ms")
        print(f"{'operation':<12} {'series':<6} {'p50':>8} {'p95':>8} {'p99':>8} {'max':>8}")
        for op in (create, connect, cancel, terminate):
            for _ in range(WARMUP):
                op(pg, env, monitor)
            total = {}
            for series in range(1, SERIES + 1):
                samples = [op(pg, env, monitor) for _ in range(SIZE)]
                for name in samples[0]:
                    values = [sample[name] for sample in samples]
                    rows += [(name, series, i, f"{v:.3f}") for i, v in enumerate(values, 1)]
                    total.setdefault(name, []).extend(values)
                    report(name, series, values)
            for name, values in total.items():
                report(name, "all", values)
    OUT.mkdir(parents=True, exist_ok=True)
    with (OUT / out_file).open("w", newline="") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(["operation", "series", "n", "ms"])
        writer.writerows(rows)


def report(name, series, values):
    stats = " ".join(f"{v:>8.1f}" for v in (*percentiles(values), max(values)))
    print(f"{name:<12} {series!s:<6} {stats}", flush=True)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "measurements.csv")
