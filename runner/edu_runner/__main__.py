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
    server = make_server((cfg.host, cfg.port), cfg.capability_key, registry, Executor(registry, cfg.cluster))
    server.serve_forever()


if __name__ == "__main__":
    main()
