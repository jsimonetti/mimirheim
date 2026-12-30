"""Physics that rules for every kind of storage can use.

Restated from IMPLEMENTATION_DETAILS section 8, "Piecewise efficiency" and
"Power derating near SOC extremes", without reference to the device classes.
Holds no rules.
"""

from collections.abc import Iterator, Sequence
from dataclasses import dataclass

from mimirheim.config.schema import EfficiencyBreakpoint, EfficiencySegment
from tests.validator.engine import TOLERANCE, Case, Finding


@dataclass(frozen=True)
class StorageStep:
    """What a storage device does in one step.

    Attributes:
        t: Step index.
        charge_kw: Power taken from the house, zero when not charging.
        discharge_kw: Power given to the house, zero when not discharging.
        before_kwh: State of charge at the start of the step.
        after_kwh: State of charge at the end of the step, None if it is missing
            from the schedule.
    """

    t: int
    charge_kw: float
    discharge_kw: float
    before_kwh: float
    after_kwh: float | None


def storage_steps(case: Case, device: str, initial_kwh: float) -> Iterator[StorageStep]:
    """Yield what a storage device does in each step, starting at the measured charge.

    An idle schedule carries no state of charge. A device at rest keeps its
    charge, so there the value of the step before is used. A device that is
    not at rest, or a solved schedule, gets None.
    """
    before = initial_kwh
    for t, setpoint in case.setpoints(device):
        after = setpoint.soc_kwh
        if after is None and case.result.dispatch_suppressed and abs(setpoint.kw) <= TOLERANCE:
            after = before
        yield StorageStep(t, max(0.0, -setpoint.kw), max(0.0, setpoint.kw), before, after)
        before = after if after is not None else before


def max_power_kw(
    segments: Sequence[EfficiencySegment] | None, curve: Sequence[EfficiencyBreakpoint] | None
) -> float:
    """Return the highest power of one direction, or 0 if it has no model."""
    if segments:
        return sum(s.power_max_kw for s in segments)
    return curve[-1].power_kw if curve else 0.0


def cell_power_range_kw(
    power_kw: float,
    segments: Sequence[EfficiencySegment] | None,
    curve: Sequence[EfficiencyBreakpoint] | None,
    *,
    charging: bool,
) -> tuple[float, float]:
    """Return the lowest and highest power at the cells for a given AC power.

    Losses make the cells receive less than is taken from the house, and give
    more than the house receives.

    With segments the total power may be divided over them in any way, and the
    schedule does not publish how. The two extremes fill the most and the least
    efficient segments first. They coincide for a single segment, so there the
    check is exact. With a curve, cell power is linear between breakpoints, so
    it is exact too. Power above the top of the model counts as the top.
    """

    def at_cells(kw: float, efficiency: float) -> float:
        return kw * efficiency if charging else kw / efficiency

    if segments:
        extremes = []
        for best_first in (True, False):
            left, total = power_kw, 0.0
            for s in sorted(segments, key=lambda s: s.efficiency, reverse=best_first):
                used = min(left, s.power_max_kw)
                total += at_cells(used, s.efficiency)
                left -= used
            extremes.append(total)
        return min(extremes), max(extremes)
    power_kw = min(power_kw, max_power_kw(segments, curve))
    for low, high in zip(curve or [], (curve or [])[1:], strict=False):
        if power_kw <= high.power_kw + TOLERANCE:
            share = (power_kw - low.power_kw) / (high.power_kw - low.power_kw)
            start = at_cells(low.power_kw, low.efficiency)
            kw = start + share * (at_cells(high.power_kw, high.efficiency) - start)
            return kw, kw
    return 0.0, 0.0


def derated_limit_kw(
    soc_kwh: float, *, full_kw: float, from_kwh: float, reduced_kw: float, at_kwh: float
) -> float:
    """Return a power limit that falls linearly from ``full_kw`` to ``reduced_kw``.

    The limit starts to fall at a charge of ``from_kwh`` and reaches
    ``reduced_kw`` at ``at_kwh``, which lies above it for charging and below it
    for discharging. Outside that range the limit is constant.
    """
    share = min(1.0, max(0.0, (soc_kwh - from_kwh) / (at_kwh - from_kwh)))
    return full_kw + share * (reduced_kw - full_kw)


def opposing_directions(case: Case, devices: Sequence[str], kind: str) -> Iterator[Finding]:
    """Yield a finding for each step in which one device charges and another discharges."""
    for t, step in enumerate(case.result.schedule):
        power = {name: step.devices[name].kw for name in devices if name in step.devices}
        charging = [name for name, kw in power.items() if kw < -TOLERANCE]
        discharging = [name for name, kw in power.items() if kw > TOLERANCE]
        if charging and discharging:
            yield Finding(
                f"{kind} {', '.join(charging)} charge while {', '.join(discharging)} discharge", t
            )
