"""Отдельный процесс worker для сценариев с SIGKILL."""

import os
import sys
import uuid

import cluster
import ledger
import snapshot
import submit


def _broken_take(*args):
    raise snapshot.CopyFailed("injected")


if __name__ == "__main__":
    pg = cluster.Cluster()
    pg._password = os.environ["POC_PROVISIONER_PASSWORD"]
    ledger._PASSWORD = os.environ["POC_APP_PASSWORD"]
    if os.environ.get("POC_CRASH") == "after_fail":
        snapshot.take = _broken_take
    command, target = sys.argv[1:]
    if command == "run":
        submit.run(pg, uuid.UUID(target))
    elif command == "take":
        submit.take(pg, target)
    elif command == "restore":
        submit.check_copy(pg, uuid.UUID(target))
    else:
        submit.archive(pg, target)
