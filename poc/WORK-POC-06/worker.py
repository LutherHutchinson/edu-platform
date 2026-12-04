"""Отдельный процесс worker для сценариев с SIGKILL."""

import os
import sys
import uuid

import cluster
import ledger
import snapshot
import storage
import submit


def _broken_dump(*args):
    raise snapshot.DumpFailed("injected")


if __name__ == "__main__":
    pg = cluster.Cluster()
    pg._password = os.environ["POC_PROVISIONER_PASSWORD"]
    ledger._PASSWORD = os.environ["POC_APP_PASSWORD"]
    if os.environ.get("POC_CRASH") == "after_fail":
        snapshot.dump = _broken_dump
    submit.run(pg, storage.Store(sys.argv[1]), uuid.UUID(sys.argv[2]))
