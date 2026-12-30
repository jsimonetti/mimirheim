"""The length of a step, and the conversion from a time to a step of the horizon.

The horizon is a row of steps of 15 minutes. Step ``t`` starts ``t`` steps after
the start of the solve and ends one step later. Readiness, the full-charge
policy and the devices all turn times into steps, and must agree: when one of
them allows a step more than the other, a departure target can be out of reach
and the whole solve has no solution.

All arithmetic is on ``timedelta``, which counts whole microseconds. So a time
on the boundary of a step is exactly on it, without a tolerance for rounding.

What this module does not do:
    - Clamp a step to the horizon. Callers know its length.
    - Read forecasts. ``mimirheim.core.forecast`` puts those on the steps.
"""

from datetime import datetime, timedelta

STEP: timedelta = timedelta(minutes=15)

# The same length in hours, to convert power in kW to energy in kWh.
STEP_HOURS: float = STEP / timedelta(hours=1)


def whole_steps(start: datetime, end: datetime, step_hours: float = STEP_HOURS) -> int:
    """Return how many whole steps fit between two times.

    Counted from the start of the solve, this is also the step in which ``end``
    lies.

    Args:
        start: The first time.
        end: The second time.
        step_hours: Length of a step in hours.

    Returns:
        The number of steps, rounded down. Negative if ``end`` is before
        ``start``.
    """
    return (end - start) // timedelta(hours=step_hours)


def first_step_from(
    time: datetime, solve_start: datetime, step_hours: float = STEP_HOURS
) -> int:
    """Return the first step that starts at or after a time.

    A time within a step rounds up: with a solve at 12:00, a car that may charge
    from 12:20 can charge from step 2, which starts at 12:30. Step 1 would begin
    too early.

    Args:
        time: The earliest time, such as the opening of a window.
        solve_start: The start of step 0.
        step_hours: Length of a step in hours.

    Returns:
        The step, 0 for a time before the solve. It can lie beyond the horizon.
    """
    return max(0, -whole_steps(time, solve_start, step_hours))


def last_step_by(time: datetime, solve_start: datetime, step_hours: float = STEP_HOURS) -> int:
    """Return the last step that ends at or before a time.

    The solver knows the charge at the end of a step. So what must be ready by a
    deadline belongs to the last step that ends in time: with a solve at 12:00
    and a departure at 13:00 that is step 3. The end of step 4 is 13:15, and
    would count charge from after the departure.

    Args:
        time: The deadline.
        solve_start: The start of step 0.
        step_hours: Length of a step in hours.

    Returns:
        The step. Negative when no step ends in time, because the deadline is in
        the past or within step 0. It can lie beyond the horizon.
    """
    return whole_steps(solve_start, time, step_hours) - 1
