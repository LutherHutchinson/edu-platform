from uuid import uuid4

import pytest
from cluster_support import clean_cluster, db_names, db_of, make_ready  # noqa: F401
from concurrency import together

from modules.environments import commands
from modules.environments.exceptions import Conflict

pytestmark = [pytest.mark.usefixtures("committed", "clean_cluster")]


# F-SNP-07, C11
@pytest.mark.parametrize("round_", range(3))
def test_two_simultaneous_freezes_with_different_tokens_freeze_once(round_):
    _, who, ref = make_ready()
    db = db_of(ref)

    def freeze():
        token = uuid4()
        try:
            return token, commands.freeze(who, ref.uuid, 1, token)
        except Conflict:
            return token, None

    results = together(freeze, 2)

    assert sorted(r is None for _, r in results) == [False, True]
    assert db + "_frz" in db_names() and db not in db_names()
    winner = next(token for token, r in results if r is not None)
    commands.unfreeze(who, ref.uuid, winner)
    assert db in db_names()
