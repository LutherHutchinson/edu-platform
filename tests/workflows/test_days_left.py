from datetime import UTC, datetime, timedelta

import pytest

from workflows.student import _counted

NOW = datetime(2026, 12, 10, 12, tzinfo=UTC)


@pytest.mark.parametrize(
    ("left", "shown", "word"),
    [
        (timedelta(hours=5), "<1", "дня"),
        (timedelta(days=1, hours=2), 1, "день"),
        (timedelta(days=2), 2, "дня"),
        (timedelta(days=5), 5, "дней"),
        (timedelta(days=11), 11, "дней"),
        (timedelta(days=21), 21, "день"),
    ],
)
def test_days_left_are_counted_in_full_days_with_a_matching_word(left, shown, word):
    item = _counted({"due_at": NOW + left}, NOW)

    assert (item["days_left"], item["days_word"]) == (shown, word)
