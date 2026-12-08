from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
from uuid import uuid4

import pytest

from modules.assessment.scoring import Score, final_score
from modules.assignments.contracts import CAP, DEDUCTION, MANUAL, LatePolicyRef

DUE = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


def policy(mode, per_day=None, max_penalty=None, cap=None):
    return LatePolicyRef(uuid4(), uuid4(), uuid4(), 1, mode, per_day, max_penalty, cap)


def deduction(per_day="10", max_penalty="50"):
    return policy(DEDUCTION, D(per_day), D(max_penalty) if max_penalty is not None else None)


def score(raw, late_by, pol, max_score="100"):
    return final_score(D(raw), D(max_score), DUE + late_by, DUE, pol)


# AC-010-16
def test_deduction_per_started_day_keeps_the_raw_score_and_the_penalty_apart():
    assert score("90", timedelta(days=2), deduction()) == Score(D("72"), D("20"))


# AC-010-17
def test_cap_limits_the_score_to_a_share_of_the_maximum():
    got = score("90", timedelta(hours=3), policy(CAP, cap=D("70")))
    assert got.final == D("70")
    assert got.penalty_percent == 0


# AC-010-18
def test_cap_does_not_raise_a_lower_score():
    assert score("40", timedelta(hours=3), policy(CAP, cap=D("70"))).final == D("40")


# AC-010-19
@pytest.mark.parametrize("late_by", [timedelta(seconds=1), timedelta(hours=23, minutes=59), timedelta(days=1)])
def test_any_part_of_a_day_counts_as_a_whole_started_day(late_by):
    assert score("100", late_by, deduction("10", "50")).penalty_percent == D("10")


def test_the_next_second_after_a_full_day_starts_the_second_day():
    assert score("100", timedelta(days=1, seconds=1), deduction("10", "50")).penalty_percent == D("20")


# AC-010-20
def test_the_penalty_is_capped_by_the_maximum_penalty():
    got = score("90", timedelta(days=9), deduction("10", "50"))
    assert (got.final, got.penalty_percent) == (D("45"), D("50"))


def test_the_score_is_never_negative_without_a_maximum_penalty():
    got = score("90", timedelta(days=30), deduction("20", None))
    assert (got.final, got.penalty_percent) == (D("0"), D("100"))


# AC-010-22
def test_a_third_digit_five_rounds_up_and_nothing_is_rounded_before_the_end():
    assert score("50.05", timedelta(hours=1), deduction("10", "50")).final == D("45.05")
    assert score("33.33", timedelta(hours=1), deduction("5", "50")).final == D("31.66")


def test_the_result_is_rounded_to_two_places_as_a_decimal():
    got = score("77", timedelta(days=1), deduction("7", "50"))
    assert got.final == D("71.61")
    assert isinstance(got.final, D) and got.final.as_tuple().exponent == -2


# AC-010-16, 22: сам штраф не округляется
def test_the_stored_penalty_is_not_rounded():
    assert score("90", timedelta(days=1), deduction("0.333", "50")).penalty_percent == D("0.333")


@pytest.mark.parametrize("late_by", [timedelta(0), timedelta(seconds=-1), timedelta(days=-3)])
def test_a_submission_on_time_is_not_penalised(late_by):
    assert score("88.5", late_by, deduction()) == Score(D("88.50"), D("0"))


def test_a_task_without_a_due_time_is_never_late():
    assert final_score(D("90"), D("100"), DUE, None, deduction()) == Score(D("90.00"), D("0"))


def test_manual_mode_and_a_missing_policy_leave_the_raw_score():
    assert score("90", timedelta(days=2), policy(MANUAL)).final == D("90")
    assert score("90", timedelta(days=2), None).final == D("90")


def test_cap_uses_the_maximum_of_the_task_not_a_hundred():
    assert score("40", timedelta(hours=1), policy(CAP, cap=D("50")), max_score="60").final == D("30")


@pytest.mark.parametrize("raw", ["-0.01", "100.01"])
def test_a_raw_score_outside_zero_and_the_maximum_is_refused(raw):
    from modules.assessment.exceptions import ValidationError

    with pytest.raises(ValidationError):
        score(raw, timedelta(0), None)
