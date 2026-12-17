import logging
import os
import sqlite3

from edu_runner.config import load
from edu_runner.executor import Executor
from edu_runner.registry import Registry
from edu_runner.server import make_server
from edu_runner.sqlite.admin import Admin
from edu_runner.sqlite.executor import SqliteExecutor
from edu_runner.sqlite.store import Store


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    cfg = load(os.environ)
    registry = Registry(cfg.registry_path)
    if cfg.engine == "sqlite":
        os.makedirs(cfg.sqlite_root, exist_ok=True)
        executor = SqliteExecutor(
            registry, cfg.sqlite_root, sqlite3.sqlite_version, cfg.ceilings, cfg.max_running, cfg.max_wait_ms
        )
        server = make_server(
            (cfg.host, cfg.port),
            cfg.capability_key,
            registry,
            executor,
            engine="sqlite",
            version=sqlite3.sqlite_version,
            admin=Admin(Store(cfg.sqlite_root), executor),
        )
        return server.serve_forever()
    executor = Executor(
        registry,
        cfg.cluster,
        max_running=cfg.max_running,
        max_sessions=cfg.max_sessions,
        session_ttl=cfg.session_ttl,
        ceilings=cfg.ceilings,
        max_wait_ms=cfg.max_wait_ms,
    )
    server = make_server((cfg.host, cfg.port), cfg.capability_key, registry, executor)
    server.serve_forever()


if __name__ == "__main__":
    main()
