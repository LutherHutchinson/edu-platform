"""Отдельный процесс worker для сценариев с SIGKILL."""

import os
import sys
import uuid

import cluster
import ledger
import storage
import submit

if __name__ == "__main__":
    pg = cluster.Cluster()
    pg._password = os.environ["POC_PROVISIONER_PASSWORD"]
    ledger._PASSWORD = os.environ["POC_APP_PASSWORD"]
    submit.run(pg, storage.Store(sys.argv[1]), uuid.UUID(sys.argv[2]))
