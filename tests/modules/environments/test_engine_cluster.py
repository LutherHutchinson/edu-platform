"""WORK-M1B-002, срез 3b: выбор провижинера по виду и движку, критерий P6"""

import pytest

from modules.environments.contracts import CHECK, POSTGRESQL, PRACTICE, SANDBOX, SQLITE
from modules.environments.provisioner import check_provisioner, for_kind, provisioner
from modules.environments.sqlite_provisioner import SqliteCluster


def test_postgres_keeps_the_same_singletons():
    assert for_kind(PRACTICE, POSTGRESQL, 3) is provisioner
    assert for_kind(SANDBOX) is provisioner
    assert for_kind(CHECK, POSTGRESQL, 1) is check_provisioner


@pytest.mark.parametrize("kind", [PRACTICE, SANDBOX])
def test_sqlite_gets_a_cluster_bound_to_the_generation(kind):
    cluster = for_kind(kind, SQLITE, 4)

    assert isinstance(cluster, SqliteCluster) and cluster.generation == 4


def test_sqlite_needs_a_generation():
    with pytest.raises(ValueError):
        for_kind(PRACTICE, SQLITE)


def test_a_sqlite_check_copy_gets_a_cluster_bound_to_the_generation():
    cluster = for_kind(CHECK, SQLITE, 1)

    assert isinstance(cluster, SqliteCluster) and cluster.generation == 1


def test_a_sqlite_check_copy_needs_a_generation():
    with pytest.raises(ValueError):
        for_kind(CHECK, SQLITE)


def test_an_unknown_engine_is_refused():
    with pytest.raises(ValueError):
        for_kind(PRACTICE, "oracle", 1)


def test_a_boolean_is_not_accepted_as_a_generation():
    with pytest.raises(ValueError):
        for_kind(CHECK, SQLITE, True)
