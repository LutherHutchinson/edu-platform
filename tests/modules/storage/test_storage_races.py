"""Одновременные команды storage на настоящих транзакциях (WORK-M1A-029, срез 1)."""

from uuid import uuid4

import pytest
from concurrency import together
from people import actor

from modules.storage import commands
from modules.storage.models import FileVersion

pytestmark = pytest.mark.usefixtures("committed")

PDF = b"%PDF-1.7 lecture"


# AC-012-10
@pytest.mark.parametrize("round_", range(3))
def test_two_completions_of_one_upload_make_one_file(root, round_):
    who = actor("content", user=uuid4())
    session = commands.start_upload(who, "a.pdf", len(PDF))

    first, second = together(lambda: commands.complete_upload(who, session.uuid, PDF))

    assert first == second
    assert FileVersion.objects.count() == 1
    assert [p.read_bytes() for p in root.rglob("*") if p.is_file()] == [PDF]
