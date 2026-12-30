"""Rules for EV chargers: EV-01 to EV-06.

While no car is connected its state of charge has no meaning, so only EV-01 and
EV-06 look at such a charger. A car that leaves within the horizon is connected
until the last step that ends by its departure.
"""

import math
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import timedelta

from mimirheim.config.schema import EvConfig
from mimirheim.core.bundle import EvInputs
from tests.validator.engine import STEP_HOURS, TOLERANCE, Case, Finding, rule
from tests.validator.storage import (
    StorageStep,
    cell_power_range_kw,
    derated_limit_kw,
    max_power_kw,
    opposing_directions,
    storage_steps,
)

_STEP = timedelta(hours=STEP_HOURS)

# Far below TOLERANCE. Keeps float error from making a step that just fits too large.
_ROUNDING_KWH = 1e-9


@dataclass(frozen=True)
class _Charger:
    """One charger with the steps in which its car can be used.

    Attributes:
        name: Device name.
        config: Its configuration.
        inputs: The measured state and the wishes for departure.
        first_charge_step: First step that starts within the charging window.
        last_step: Last step that ends by the departure. It is -1 when the car
            leaves during the first step, and None when no departure is known or
            it lies beyond the horizon.
    """

    name: str
    config: EvConfig
    inputs: EvInputs
    first_charge_step: int
    last_step: int | None

    def connected(self, t: int) -> bool:
        """Return whether the car is there during all of step ``t``."""
        return self.inputs.available and (self.last_step is None or t <= self.last_step)

    def may_charge(self, t: int) -> bool:
        """Return whether the car is there and its charging window is open."""
        return self.connected(t) and t >= self.first_charge_step


def _chargers(case: Case) -> Iterator[_Charger]:
    now = case.bundle.solve_time_utc
    for name, config in case.config.ev_chargers.items():
        inputs = case.bundle.ev_inputs.get(name)
        if inputs is None:
            continue
        first = 0
        if inputs.window_earliest is not None:
            first = max(0, math.ceil((inputs.window_earliest - now) / _STEP))
        # A departure in the past is an old message that was never cleared. It
        # says nothing about the car that is connected now.
        leaves = inputs.window_latest
        last = None
        if leaves is not None and leaves > now:
            whole_steps = (leaves - now) // _STEP
            if whole_steps <= len(case.bundle.horizon_prices):
                last = whole_steps - 1
        yield _Charger(name, config, inputs, first, last)


def _steps(case: Case) -> Iterator[tuple[_Charger, StorageStep]]:
    """Yield the steps of every charger with a car, also after that has left."""
    for charger in _chargers(case):
        if charger.inputs.available:
            for step in storage_steps(case, charger.name, charger.inputs.soc_kwh):
                yield charger, step


def _max_charge_kw(config: EvConfig) -> float:
    return max_power_kw(config.charge_segments, None)


def _charge_limit_kw(config: EvConfig, soc_kwh: float) -> float:
    """Return the highest charge power at a state of charge, with the derating near full."""
    full = _max_charge_kw(config)
    if config.reduce_charge_above_soc_kwh is None or config.reduce_charge_min_kw is None:
        return full
    return derated_limit_kw(
        soc_kwh,
        full_kw=full,
        from_kwh=config.reduce_charge_above_soc_kwh,
        reduced_kw=config.reduce_charge_min_kw,
        at_kwh=config.capacity_kwh,
    )


@rule("EV-01")
def no_power_without_a_car(case: Case) -> Iterator[Finding]:
    """An absent car gets no power, and none is charged before its window opens."""
    for charger in _chargers(case):
        for t, setpoint in case.setpoints(charger.name):
            if abs(setpoint.kw) <= TOLERANCE:
                continue
            if not charger.connected(t):
                yield Finding(f"power is {setpoint.kw:.4f} kW without a car", t, charger.name)
            elif setpoint.kw < 0 and not charger.may_charge(t):
                yield Finding(
                    f"charges {-setpoint.kw:.4f} kW before the window opens", t, charger.name
                )


@rule("EV-02")
def charge_and_power_stay_in_range(case: Case) -> Iterator[Finding]:
    """Charge stays between minimum and capacity, and power within the segments.

    A car that is measured outside its range moves towards it in every step in
    which the charger can do that, and never further away. Without discharge
    segments the highest discharge power is zero.
    """
    for charger, step in _steps(case):
        config = charger.config
        for direction, kw, limit in (
            ("charge", step.charge_kw, _max_charge_kw(config)),
            ("discharge", step.discharge_kw, max_power_kw(config.discharge_segments, None)),
        ):
            if kw > limit + TOLERANCE:
                yield Finding(f"{direction} of {kw:.4f} kW is above {limit} kW", step.t, charger.name)
        if step.after_kwh is None:
            continue
        can_discharge = charger.connected(step.t) and bool(config.discharge_segments)
        for bound, sign, can_recover in (
            (config.min_soc_kwh, 1.0, charger.may_charge(step.t)),
            (config.capacity_kwh, -1.0, can_discharge),
        ):
            shortfall = sign * (bound - step.after_kwh)
            shortfall_before = sign * (bound - step.before_kwh)
            if shortfall <= TOLERANCE:
                continue
            if shortfall_before <= TOLERANCE:
                message = f"charge of {step.after_kwh:.4f} kWh passes {bound} kWh"
            elif shortfall > shortfall_before + TOLERANCE:
                message = f"charge of {step.after_kwh:.4f} kWh moves away from {bound} kWh"
            elif can_recover and shortfall > shortfall_before - TOLERANCE:
                message = f"charge of {step.after_kwh:.4f} kWh does not return towards {bound} kWh"
            else:
                continue
            yield Finding(message, step.t, charger.name)


@rule("EV-03")
def charge_follows_power(case: Case) -> Iterator[Finding]:
    """The change in charge is what the power leaves after losses."""
    for charger, step in _steps(case):
        if step.after_kwh is None:
            yield Finding("the schedule has no state of charge", step.t, charger.name)
            continue
        config = charger.config
        stored = cell_power_range_kw(step.charge_kw, config.charge_segments, None, charging=True)
        drawn = cell_power_range_kw(
            step.discharge_kw, config.discharge_segments, None, charging=False
        )
        lowest = (stored[0] - drawn[1]) * STEP_HOURS
        highest = (stored[1] - drawn[0]) * STEP_HOURS
        change = step.after_kwh - step.before_kwh
        if not lowest - TOLERANCE <= change <= highest + TOLERANCE:
            yield Finding(
                f"charge changes by {change:.4f} kWh, but the power gives "
                f"{lowest:.4f} to {highest:.4f} kWh",
                step.t,
                charger.name,
            )


def _reachable_kwh(charger: _Charger, last_step: int) -> float:
    """Return the highest charge the car can have at the end of ``last_step``.

    README, "Departure target" and "EV charge derating": the target is lowered
    to what the charger can reach before the deadline. Charging at the limit
    in every step gives the most, also with a taper: more charge lowers the
    limit of the next step by less than it adds, unless the car is full anyway.

    A step at the minimum charge power that would pass the capacity cannot be
    made. So the last bit before full can be unreachable, and so can an amount
    between what one number of steps and the next can give. Where the taper lies
    below the minimum, the minimum does not apply.

    A given number of charging steps reaches one unbroken range, from all steps
    at the least to all at the most. This tries every number of them, and for a
    V2H car also every number of discharging steps before that. A car that can
    only do better by charging first is judged too mildly, never too strictly.
    """
    config = charger.config
    start, capacity = charger.inputs.soc_kwh, config.capacity_kwh
    minimum = config.min_charge_kw or 0.0
    full = _max_charge_kw(config)
    if minimum > full:
        return start
    least = cell_power_range_kw(minimum, config.charge_segments, None, charging=True)[0]
    least *= STEP_HOURS

    def minimum_applies(soc: float) -> bool:
        return _charge_limit_kw(config, soc) >= minimum

    def most_after_a_step(soc: float) -> float:
        # The highest of the range fills the most efficient segments first.
        limit = _charge_limit_kw(config, soc)
        stored = cell_power_range_kw(limit, config.charge_segments, None, charging=True)[1]
        return min(capacity, soc + stored * STEP_HOURS)

    drawn_least = drawn_most = 0.0
    given_kw = max_power_kw(config.discharge_segments, None)
    if given_kw > 0.0 and given_kw >= (config.min_discharge_kw or 0.0):
        segments = config.discharge_segments
        lowest = cell_power_range_kw(config.min_discharge_kw or 0.0, segments, None, charging=False)
        highest = cell_power_range_kw(given_kw, segments, None, charging=False)
        drawn_least, drawn_most = lowest[0] * STEP_HOURS, highest[1] * STEP_HOURS

    best = start
    steps = last_step + 1
    for discharging in range(steps + 1 if drawn_most > 0.0 else 1):
        low = high = start
        if discharging:
            low = max(config.min_soc_kwh, start - discharging * drawn_most)
            high = start - discharging * drawn_least
            if high < low:
                break
        for _ in range(min(steps - discharging, steps - charger.first_charge_step)):
            if minimum_applies(high):
                # Only from here does a step at the minimum still fit.
                high = min(high, capacity - least + _ROUNDING_KWH)
            if high < low:
                break
            if minimum_applies(low):
                low += least
            high = most_after_a_step(high)
            best = max(best, high)
    return best


@rule("EV-04")
def departure_target_is_met(case: Case) -> Iterator[Finding]:
    """The car leaves with its target charge, or as close to it as it can get.

    Only the charger limits what is reachable. A grid connection that is too
    small for the target gives no schedule at all, which BAL-02 reports.
    """
    for charger in _chargers(case):
        target, last = charger.inputs.target_soc_kwh, charger.last_step
        if not charger.inputs.available or target is None or last is None:
            continue
        required = min(target, _reachable_kwh(charger, last))
        for step in storage_steps(case, charger.name, charger.inputs.soc_kwh):
            if (
                step.t == last
                and step.after_kwh is not None
                and step.after_kwh < required - TOLERANCE
            ):
                yield Finding(
                    f"leaves with {step.after_kwh:.4f} kWh; the target is {target} kWh, of which "
                    f"{required:.4f} kWh is reachable",
                    step.t,
                    charger.name,
                )


@rule("EV-05")
def power_is_derated_and_not_below_the_minimum(case: Case) -> Iterator[Finding]:
    """Near full the limit falls, and a charger runs at its minimum power or rests.

    Both follow the charge at the start of the step. Where the limit lies below
    the minimum, the car draws less than the charger offers and only the limit
    applies.
    """
    for charger, step in _steps(case):
        config = charger.config
        limit = _charge_limit_kw(config, step.before_kwh)
        # At full power EV-02 applies.
        if limit < _max_charge_kw(config) and step.charge_kw > limit + TOLERANCE:
            yield Finding(
                f"charge of {step.charge_kw:.4f} kW is above the {limit:.4f} kW allowed at "
                f"{step.before_kwh:.4f} kWh",
                step.t,
                charger.name,
            )
        min_charge = config.min_charge_kw
        if min_charge is not None and limit < min_charge + TOLERANCE:
            min_charge = None
        for direction, kw, minimum in (
            ("charge", step.charge_kw, min_charge),
            ("discharge", step.discharge_kw, config.min_discharge_kw),
        ):
            if minimum is not None and TOLERANCE < kw < minimum - TOLERANCE:
                yield Finding(
                    f"{direction} of {kw:.4f} kW is below {minimum} kW", step.t, charger.name
                )


@rule("EV-06")
def cars_share_one_direction(case: Case) -> Iterator[Finding]:
    """No V2H car charges while another discharges; that only loses energy.

    A car without V2H may charge from another car, because it can have a
    deadline during expensive hours.
    """
    v2h = [name for name, config in case.config.ev_chargers.items() if config.discharge_segments]
    yield from opposing_directions(case, v2h, "cars")
