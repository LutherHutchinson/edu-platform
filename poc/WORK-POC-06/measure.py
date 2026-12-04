import csv
import statistics
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path

import cluster
import ledger
import snapshot
import storage
import submit

OUT = Path(__file__).resolve().parents[2] / "docs/06-quality/poc/evidence/WORK-POC-06"
# прогрев, число серий, операций в серии, последний выводимый перцентиль
PLANS = {"small": (10, 3, 100, "p99"), "large": (2, 3, 20, "p95")}
LARGE_ROWS = 1_000_000
BUSY_SECONDS = 1.0


def timed(fn):
    started = time.perf_counter()
    result = fn()
    return (time.perf_counter() - started) * 1000, result


def freeze_idle(bench):
    return _freeze(bench)


def freeze_drain(bench):
    """Заморозка, пока выполняется запрос, который укладывается в drain."""
    with cluster.connect(bench.env.db, bench.env.role, bench.env.password) as conn:
        thread = threading.Thread(target=conn.execute, args=(f"SELECT pg_sleep({BUSY_SECONDS})",))
        thread.start()
        _wait_sleeping(bench.monitor, conn.info.backend_pid)
        spent = _freeze(bench)
        thread.join()
    return spent


def dump_seal(bench):
    path = bench.tmp / submit.DUMP
    dumped, _ = timed(lambda: snapshot.dump(bench.pg, bench.env.db, path))

    def seal():
        snapshot.verify(bench.pg, path)
        manifest = bench.store.create(db=bench.env.db, engine_version=ledger.ENGINE_VERSION)
        bench.store.add(manifest, submit.DUMP, path)
        bench.store.seal(manifest)
        return manifest

    sealed, manifest = timed(seal)
    bench.sizes.append(path.stat().st_size)
    bench.manifest = manifest
    return {"dump": dumped, "seal": sealed}


def restore(bench):
    path = bench.store.fetch(bench.manifest, submit.DUMP)
    spent, copy = timed(lambda: snapshot.restore(bench.pg, path))
    bench.pg.drop_env(copy)
    return {"restore": spent}


def full(bench):
    attempt = ledger.new_attempt(bench.env.db)

    def send():
        op = submit.accept(bench.pg, attempt, str(uuid.uuid4()))
        return submit.run(bench.pg, bench.store, op)

    spent, status = timed(send)
    if status != "succeeded":
        raise RuntimeError(f"submission {status}: attempt={attempt}")
    return {"full": spent}


class Bench:
    def __init__(self, pg, env, monitor, tmp):
        self.pg, self.env, self.monitor, self.tmp = pg, env, monitor, tmp
        self.store = storage.Store(tmp / "store")
        self.sizes = []
        self.manifest = None


def _freeze(bench):
    token = uuid.uuid4()
    spent, _ = timed(lambda: snapshot.freeze(bench.pg, bench.env.db, token))
    snapshot.unfreeze(bench.pg, bench.env.db, token)
    return {"freeze": spent}


def _wait_sleeping(monitor, pid):
    query = "SELECT 1 FROM pg_stat_activity WHERE pid = %s AND wait_event = 'PgSleep'"
    deadline = time.monotonic() + 5
    while not monitor.execute(query, [pid]).fetchone():
        if time.monotonic() > deadline:
            raise TimeoutError(f"backend {pid} is not sleeping")
        time.sleep(0.01)


def grow(env, rows):
    with cluster.connect(env.db, env.role, env.password) as conn:
        have = conn.execute("SELECT count(*) FROM agro.reading").fetchone()[0]
        conn.execute("SELECT setseed(0.42)")
        conn.execute(
            "INSERT INTO agro.reading SELECT 1 + i %% 100, timestamptz '2026-01-01' + i * interval '1 hour',"
            " random() * 40 FROM generate_series(%s::int, %s::int) i",
            [have + 1, rows],
        )


def percentiles(values, last):
    q = statistics.quantiles(values, n=100, method="inclusive")
    names = {"p50": q[49], "p95": q[94], "p99": q[98]}
    keys = list(names)[: list(names).index(last) + 1]
    return [(k, names[k]) for k in keys] + [("max", max(values))]


def report(size, name, series, values, last):
    stats = " ".join(f"{k}={v:.1f}" for k, v in percentiles(values, last))
    print(f"{size:<6} {name:<13} {series!s:<4} {stats}", flush=True)


def measure(bench, size, rows):
    warmup, count, length, last = PLANS[size]
    with cluster.admin() as conn:
        db_size = conn.execute("SELECT pg_database_size(%s)", [bench.env.db]).fetchone()[0]
    print(f"{size}: database {db_size} bytes, warmup {warmup}, series {count} x {length}, ms", flush=True)
    for op in (freeze_idle, freeze_drain, dump_seal, restore, full):
        for _ in range(warmup):
            op(bench)
        total = {}
        for series in range(1, count + 1):
            samples = [op(bench) for _ in range(length)]
            for key in samples[0]:
                # имя функции различает заморозку без нагрузки и с drain
                name = op.__name__ if key == "freeze" else key
                values = [sample[key] for sample in samples]
                rows += [(size, name, series, i, f"{v:.3f}") for i, v in enumerate(values, 1)]
                total.setdefault(name, []).extend(values)
                report(size, name, series, values, last)
        for name, values in total.items():
            report(size, name, "all", values, last)
    print(f"{size}: dump {min(bench.sizes)}..{max(bench.sizes)} bytes", flush=True)


def main(out_file):
    pg = cluster.Cluster()
    pg.bootstrap()
    ledger.setup()
    rows = []
    for size in PLANS:
        env = pg.create_env()
        ledger.register(env)
        if size == "large":
            grow(env, LARGE_ROWS)
        with cluster.admin() as monitor, tempfile.TemporaryDirectory() as tmp:
            measure(Bench(pg, env, monitor, Path(tmp)), size, rows)
        pg.drop_env(env)
    OUT.mkdir(parents=True, exist_ok=True)
    with (OUT / out_file).open("w", newline="") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(["size", "operation", "series", "n", "ms"])
        writer.writerows(rows)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "measurements.csv")
