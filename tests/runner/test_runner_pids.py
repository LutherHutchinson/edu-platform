"""pids_limit контейнера считает и потоки: запуск занимает обработчик, исполнитель и таймер."""

import re
from pathlib import Path

COMPOSE = Path(__file__).parents[2] / "deploy/compose.yaml"
THREADS_PER_RUN = 3
SERVICE_THREADS = 32


def test_runner_pids_limit_holds_every_allowed_run():
    runner = re.search(r"^  runner:\n(.*?)(?=^  \S)", COMPOSE.read_text(encoding="utf-8"), re.M | re.S).group(1)
    pids = int(re.search(r"pids_limit: (\d+)", runner).group(1))
    running = int(re.search(r"RUNNER_MAX_RUNNING:-(\d+)", runner).group(1))

    assert pids >= running * THREADS_PER_RUN + SERVICE_THREADS
