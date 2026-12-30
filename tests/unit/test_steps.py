"""Unit tests for mimirheim/core/steps.py: from a time to a step of the horizon.

The horizon in these tests starts at 12:00, so step 0 runs until 12:15.
"""

from datetime import UTC, datetime

import pytest

from mimirheim.core.steps import first_step_from, last_step_by, whole_steps

NOON = datetime(2026, 1, 1, 12, tzinfo=UTC)


def _at(time: str) -> datetime:
    return datetime.fromisoformat(f"2026-01-01T{time}+00:00")


@pytest.mark.parametrize(
    ("time", "steps"),
    [
        ("12:00", 0),
        ("12:14:59.999999", 0),
        ("12:15", 1),
        ("13:07", 4),
        ("11:45", -1),
        # Part of a step before the start counts as a step before it.
        ("11:59:59.999999", -1),
    ],
)
def test_whole_steps(time: str, steps: int) -> None:
    assert whole_steps(NOON, _at(time)) == steps


@pytest.mark.parametrize(
    ("time", "step"),
    [
        ("12:00", 0),
        # Charging in step 0 would begin before 12:00:00.000001.
        ("12:00:00.000001", 1),
        ("12:15", 1),
        ("12:20", 2),
        ("09:00", 0),
    ],
)
def test_first_step_from_a_time_never_starts_before_it(time: str, step: int) -> None:
    assert first_step_from(_at(time), NOON) == step


@pytest.mark.parametrize(
    ("time", "step"),
    [
        ("13:00", 3),
        ("13:14:59.999999", 3),
        ("13:15", 4),
        ("12:15", 0),
    ],
)
def test_last_step_by_a_time_never_ends_after_it(time: str, step: int) -> None:
    assert last_step_by(_at(time), NOON) == step


@pytest.mark.parametrize("time", ["12:14", "12:00", "11:50", "09:00"])
def test_no_step_ends_by_a_time_within_step_0(time: str) -> None:
    assert last_step_by(_at(time), NOON) < 0


def test_a_step_of_another_length() -> None:
    assert whole_steps(NOON, _at("15:30"), step_hours=1.0) == 3
    assert first_step_from(_at("15:30"), NOON, step_hours=1.0) == 4
