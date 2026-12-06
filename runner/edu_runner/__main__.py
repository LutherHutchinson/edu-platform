import logging
import os

from edu_runner.config import load
from edu_runner.executor import Executor
from edu_runner.registry import Registry
from edu_runner.server import make_server


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    cfg = load(os.environ)
    registry = Registry(cfg.registry_path)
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
