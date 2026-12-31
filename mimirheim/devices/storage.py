"""The charge of storage devices: its recovery, and what it is after a solve.

Batteries, hybrid inverters and cars share these functions.
``allow_charge_recovery`` is part of building the model. The others work without
a solve and answer what idling and control arbitration ask afterwards: is a
measured charge out of range, where is the charge in each step, and how far can
the power still move.

What this module does not do:
    - Read device configs. Callers pass the numbers.
    - Decide which device enforces zero exchange. ``control_arbitration`` does.
"""

from collections.abc import Mapping, Sequence
from typing import Any, NamedTuple

from mimirheim.config.schema import EfficiencySegment
from mimirheim.core.bundle import ScheduleStep
from mimirheim.core.context import ModelContext
from mimirheim.core.enforcement import ROUNDING_TOLERANCE
from mimirheim.core.recovery import allow_recovery
from mimirheim.core.steps import STEP_HOURS

# How far, in kWh, a measured charge may lie outside its range before it has to
# return. It absorbs the rounding of a percentage that was converted to kWh.
_RANGE_TOLERANCE_KWH: float = 1e-4

# Smallest SoC tolerance at full and empty, as a fraction of capacity_kwh
# (0.1 %). It absorbs solver rounding on a planned arrival at either bound
# when headroom_margin_kw is 0; see bound_tolerance_kwh.
_BOUND_TOLERANCE_FRACTION: float = 0.001


class RecoveringCharge(NamedTuple):
    """The charge of a storage device that may start outside its range, in kWh.

    Attributes:
        real: The charge at the end of each step. It may still be outside.
        within_range: The same, moved to the nearest limit. Derating lines and
            the low-charge penalty use it, because they are only defined
            inside the range.
        start_within_range: The measured charge, moved to the nearest limit.
    """

    real: dict[int, Any]
    within_range: Mapping[int, Any]
    start_within_range: float


def allow_charge_recovery(
    ctx: ModelContext,
    *,
    device: str,
    soc: Mapping[int, Any],
    start_kwh: float,
    lowest_kwh: float,
    highest_kwh: float,
    most_stored_kwh: float,
    most_drawn_kwh: float,
    charge_steps: range | None = None,
    discharge_steps: range | None = None,
) -> RecoveringCharge:
    """Let a charge that is measured outside its range return to it first.

    Args:
        ctx: The current solve context.
        device: Name of the device, for the log.
        soc: Solver variables for the charge at the end of each step. Their
            bounds are the range.
        start_kwh: The measured charge.
        lowest_kwh: Lower end of the range.
        highest_kwh: Upper end of the range.
        most_stored_kwh: The most energy that a step of charging adds to the
            cells of a device that is at ``lowest_kwh``.
        most_drawn_kwh: The most energy that a step of discharging takes from
            the cells. 0 for a device that cannot discharge.
        charge_steps: The steps in which the device may charge, or None for all.
        discharge_steps: The same for discharging.

    Returns:
        The real charge, for use wherever that is meant, and the charge within
        the range. They are the same when ``start_kwh`` lies in the range.
    """
    too_low = start_kwh < lowest_kwh
    step_kwh, allowed = (
        (most_stored_kwh, charge_steps) if too_low else (-most_drawn_kwh, discharge_steps)
    )
    real = allow_recovery(
        ctx,
        device=device,
        state=soc,
        start=start_kwh,
        low=lowest_kwh,
        high=highest_kwh,
        best=lambda t, kwh: kwh + (step_kwh if allowed is None or t in allowed else 0.0),
        kwh_per_unit=1.0,
        worst=0.0 if too_low else start_kwh,
    )
    return RecoveringCharge(real, soc, min(max(start_kwh, lowest_kwh), highest_kwh))


def is_outside_range(soc_kwh: float, lowest_kwh: float, highest_kwh: float) -> bool:
    """Return whether a measured charge lies outside its range, give or take rounding."""
    return (
        soc_kwh < lowest_kwh - _RANGE_TOLERANCE_KWH
        or soc_kwh > highest_kwh + _RANGE_TOLERANCE_KWH
    )


def headroom_kw(limit_kw: float, kw: float) -> float:
    """Return how much further a device can move towards charging.

    It can charge more, up to its limit, or discharge less. For the other
    direction, pass the discharge limit and ``-kw``.

    Args:
        limit_kw: The highest charge power in kW.
        kw: The planned power in kW. Positive is discharge.

    Returns:
        Headroom in kW. Non-negative.
    """
    charge_kw = -kw if kw < 0.0 else 0.0
    discharge_kw = kw if kw > 0.0 else 0.0
    return max(0.0, limit_kw - charge_kw + discharge_kw)


def segment_efficiency(segments: Sequence[EfficiencySegment], power_kw: float) -> float:
    """Return the efficiency of the segment that a power falls into.

    Segments fill in order. A power exactly between two segments is in the
    first, and a power above the total is in the last.

    Args:
        segments: The efficiency segments, at least one.
        power_kw: Power in kW. Non-negative.
    """
    cumulative = 0.0
    for segment in segments:
        cumulative += segment.power_max_kw
        if power_kw <= cumulative:
            return segment.efficiency
    return segments[-1].efficiency


def soc_trajectory(
    name: str,
    measured_kwh: float | None,
    capacity_kwh: float,
    schedule: list[ScheduleStep],
    fill_from_power: bool,
) -> list[tuple[float | None, float | None]]:
    """Return the (start, end) state of charge of one storage device for every step.

    ``DeviceSetpoint.soc_kwh`` is the state of charge at the end of a step, so
    the start of a step is the end of the previous one, and the start of the
    first step is the measured SoC.

    When a step carries no ``soc_kwh`` (a dispatch-suppressed schedule zeroes
    storage and drops the SoC), the end is estimated from the start:

    - Battery (``fill_from_power``): the start minus the planned power over
      one step, clamped to ``[0, capacity_kwh]`` (not to ``min_soc_kwh``, so a
      measured SoC below the minimum is not moved up). Efficiency losses are
      ignored; the result only needs to locate the battery relative to full
      and empty.
    - Hybrid inverter: the start, unchanged. Its net AC power includes its own
      PV, so it says nothing about the battery; carrying the SoC forward keeps
      a full or empty hybrid gated.

    Args:
        name: Device name in the schedule devices.
        measured_kwh: Measured SoC at the start of the first step, or None.
        capacity_kwh: Usable capacity in kWh.
        schedule: The solved schedule.
        fill_from_power: Estimate a missing end SoC from planned power.

    Returns:
        One ``(start_kwh, end_kwh)`` pair per schedule step. Either value is
        None when it cannot be determined (no measured SoC and no published
        SoC so far).
    """
    start = measured_kwh
    trajectory: list[tuple[float | None, float | None]] = []
    for step in schedule:
        sp = step.devices.get(name)
        if sp is not None and sp.soc_kwh is not None:
            end: float | None = sp.soc_kwh
        elif start is not None and fill_from_power:
            # kw > 0 is discharge, so SoC falls by kw * step length.
            kw = sp.kw if sp is not None else 0.0
            end = min(capacity_kwh, max(0.0, start - kw * STEP_HOURS))
        else:
            end = start
        trajectory.append((start, end))
        start = end
    return trajectory


def bound_tolerance_kwh(capacity_kwh: float, headroom_margin_kw: float) -> float:
    """Return how close to full or empty, in kWh, counts as at the bound.

    The energy to sustain ``headroom_margin_kw`` for one step, and at least
    0.1 % of capacity, so solver rounding does not make a full or empty
    battery eligible when the margin is 0. ``near_bounds`` adds
    ``ROUNDING_TOLERANCE``, for a SoC exactly at this distance. See
    IMPLEMENTATION_DETAILS.md §9, subsection "Battery eligibility".

    Args:
        capacity_kwh: Usable capacity in kWh.
        headroom_margin_kw: ``control.headroom_margin_kw``.

    Returns:
        Tolerance in kWh.
    """
    return max(headroom_margin_kw * STEP_HOURS, capacity_kwh * _BOUND_TOLERANCE_FRACTION)


def near_bounds(
    start_kwh: float,
    end_kwh: float | None,
    floor_kwh: float,
    capacity_kwh: float,
    tolerance_kwh: float,
) -> tuple[bool, bool]:
    """Return whether the step is near full and whether it is near empty.

    The start- or end-of-step SoC within ``tolerance_kwh`` of ``capacity_kwh``
    (or of ``floor_kwh``) counts, give or take solver rounding. Checking the
    end catches a planned charge or discharge that already uses the remaining
    room during the step.

    Args:
        start_kwh: Start-of-step SoC in kWh.
        end_kwh: End-of-step SoC in kWh, or None if unknown.
        floor_kwh: Effective lower SoC bound in kWh.
        capacity_kwh: Usable capacity in kWh.
        tolerance_kwh: From ``bound_tolerance_kwh``.

    Returns:
        ``(near_full, near_empty)``.
    """
    socs = [s for s in (start_kwh, end_kwh) if s is not None]
    reach_kwh = tolerance_kwh + ROUNDING_TOLERANCE
    near_full = any(s >= capacity_kwh - reach_kwh for s in socs)
    near_empty = any(s <= floor_kwh + reach_kwh for s in socs)
    return near_full, near_empty
